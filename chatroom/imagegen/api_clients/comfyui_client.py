"""ComfyUI 工作流 API 客户端

通过本地或远程 ComfyUI 实例的 HTTP API 生成图片：
- 加载工作流 JSON 模板
- 替换占位符 → 提交任务 → 轮询结果 → 下载图片

配置映射：
  source    → 服务来源（runninghub-intl / runninghub-cn / local）
  api_key   → RunningHub 密钥，与 source 拼成完整服务地址；本地留空
  model     → 工作流文件名（相对 workflow/ 目录）
  wait_seconds → 此模型的出图等待上限

工作流占位符（在 JSON 中使用 `${xxx}` 格式；历史工作流也兼容 `$prompt`）：
  ${prompt}           ← 用户提示词，可单独成串，也可嵌在字符串中
  ${seed}             ← 每次随机的种子（插件仅做桥梁，避免重复出同一张图）

采样步数、引导强度、画风、负面词和尺寸都由工作流 JSON 的节点自身决定，
插件不再替换 ${steps}/${cfg}——这些绘图细节不属于插件职责。
"""

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote, urlencode, urlsplit, urlunsplit

import base64
import io
import ipaddress
import json
import os
import random
import socket
import time
import urllib.error
import urllib.request

from PIL import Image

from .base_client import BaseApiClient, NonRetryableError, logger
from .client_context import DEFAULT_QUEUE_OWNER_ID

_MAX_REMOTE_DOWNLOAD_BYTES = 64 * 1024 * 1024


def _remote_download_url_safe(url: str) -> bool:
    """仅允许公网 http/https 地址（拒绝私网/回环/链路本地/保留地址）。"""
    try:
        parsed = urlsplit(str(url or ""))
        if parsed.scheme not in ("https", "http") or not parsed.hostname:
            return False
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        infos = socket.getaddrinfo(parsed.hostname, port, proto=socket.IPPROTO_TCP)
        if not infos:
            return False
        for info in infos:
            ip = ipaddress.ip_address(info[4][0])
            if (ip.is_private or ip.is_loopback or ip.is_link_local
                    or ip.is_reserved or ip.is_multicast or ip.is_unspecified):
                return False
        return True
    except Exception:  # noqa: BLE001
        return False


@dataclass(frozen=True)
class ComfyOutputImage:
    """history 中的一张输出图，保留 /view 所需的完整定位信息。"""

    filename: str
    subfolder: str = ""
    image_type: str = "output"


class ComfyUIClient(BaseApiClient):
    """ComfyUI 工作流 API 客户端"""

    format_name = "comfyui"

    # 各来源的固定服务地址前缀；密钥由代码拼到 /proxy/ 后面。
    SOURCE_BASES = {
        "runninghub-intl": "https://www.runninghub.ai/proxy/",
        "runninghub-cn": "https://www.runninghub.cn/proxy/",
        "local": "http://127.0.0.1:8188",
    }

    # 产物类型：图片（PIL 校验）或 latent 文件（原样接收，不解密不解析）。
    LATENT_EXTENSION = ".latent"
    MAX_LATENT_BYTES = 64 * 1024 * 1024
    IMAGE_FILE_TYPES = {
        "png", "jpg", "jpeg", "gif", "webp",
        "image", "image/png", "image/jpeg", "image/gif", "image/webp",
    }
    IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp"}
    LATENT_FILE_TYPES = {"latent", "application/octet-stream", "application/x-latent"}

    @classmethod
    def _is_latent_filename(cls, filename: str) -> bool:
        """按扩展名判断产物是否为 latent 文件。"""
        return str(filename or "").strip().lower().endswith(cls.LATENT_EXTENSION)

    @staticmethod
    def _artifact_meta(filename: str, kind: str) -> Dict[str, str]:
        """记录本次下载的产物信息，供流水线区分图片与 latent 文件。"""
        return {
            "filename": str(filename or ""),
            "kind": kind,
            "mime": "application/octet-stream" if kind == "latent" else "",
        }

    @classmethod
    def _base_url_from_config(cls, source: str, api_key: str, local_url: str = "") -> str:
        """按来源生成服务地址：本地用模型填的请求地址，RunningHub 由来源 + 密钥拼接。"""
        origin = str(source or "runninghub-intl").strip()
        key = str(api_key or "").strip()
        if origin == "local":
            url = str(local_url or "").strip().rstrip("/")
            if not url:
                return cls.SOURCE_BASES["local"]
            return url if url.lower().startswith(("http://", "https://")) else f"http://{url}"
        if not key:
            return cls.SOURCE_BASES["local"]
        if key.lower().startswith(("http://", "https://")):
            return key.rstrip("/")
        base = cls.SOURCE_BASES.get(origin, cls.SOURCE_BASES["runninghub-intl"])
        return f"{base}{key}"

    def _resolve_workflow_file(self, workflow_name: str) -> str:
        """定位工作流 JSON：绝对路径原样用；相对路径相对生图数据目录的 workflow/。

        2026-12-20：workflow/ 在工作区共享目录 maichat/artjournal_data 下，
        优先用 ClientContext 传入的 plugin_dir（= ImageGenHost.plugin_dir）。
        """
        name = str(workflow_name or "").strip()
        if os.path.isabs(name):
            return name
        plugin_dir = str(getattr(self.ctx, "plugin_dir", "") or "").strip()
        if not plugin_dir:
            # 兜底：从本文件往上找含 host/registry.sqlite3 的工作区根 ⇒ maichat/artjournal_data
            workspace = None
            try:
                from ...hostinfo import default_imagegen_data_dir, find_workspace_root

                workspace = find_workspace_root(os.path.dirname(os.path.abspath(__file__)))
            except Exception:  # noqa: BLE001
                workspace = None
            if workspace is not None:
                plugin_dir = str(default_imagegen_data_dir(workspace))
            else:
                plugin_root = os.path.dirname(
                    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
                )
                plugin_dir = os.path.join(plugin_root, "artjournal_data")
        return os.path.join(plugin_dir, "workflow", name)

    def _build_opener(
        self,
        wait_seconds: Any = None,
        model_config: Optional[Dict[str, Any]] = None,
    ) -> Tuple[urllib.request.OpenerDirector, int]:
        """构建 opener（按本次模型配置决定是否走代理），返回 (opener, wait_seconds)。

        代理是模型级字段：use_proxy 勾选时用 proxy_url 走代理，否则直连。
        wait_seconds 来自本次命中的模型配置（模型级字段），与代理连接超时是两套语义。
        """
        cfg = model_config or {}
        use_proxy = bool(cfg.get("use_proxy", False))
        proxy_url = str(cfg.get("proxy_url") or "").strip()
        if use_proxy and proxy_url:
            logger.info(f"{self.log_prefix} (ComfyUI) 代理已启用: {proxy_url}")
            proxy_handler = urllib.request.ProxyHandler({
                'http': proxy_url,
                'https': proxy_url,
            })
            opener = urllib.request.build_opener(proxy_handler)
        else:
            # 显式传空 ProxyHandler：不走代理时真正直连，不继承系统/环境变量代理。
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        # 2026-12-22：0=无限制（不设轮询超时），不再把 0 吞成 120
        try:
            wait_seconds = int(wait_seconds if wait_seconds is not None else 120)
        except (TypeError, ValueError):
            wait_seconds = 120
        if wait_seconds < 0:
            wait_seconds = 0
        return opener, wait_seconds

    def _get_client_id(self) -> str:
        """ComfyUI 任务归属标识：同一 Bot 稳定、不同 Bot 互不相同。

        由 ClientContext 按该 Bot 的 data_dir 自动生成，不暴露给用户配置。
        提交前查 /queue 时只跳过「本 Bot 自己的」重复任务，避免多个 Bot
        共用同一 ComfyUI 服务时互相误判、原地爆炸。
        getattr 兜底用于兼容测试桩与外部自定义 ctx。
        """
        return str(
            getattr(self.ctx, "queue_owner_id", None) or DEFAULT_QUEUE_OWNER_ID
        )

    def _queue_has_own_task(self, base_url: str, opener: urllib.request.OpenerDirector) -> bool:
        """检查 ComfyUI 队列中是否已有本机器人(client_id)的待处理任务。

        仅在队列中不存在本机器人任务时才允许新提交，避免重复请求滚雪球式堆积。
        """
        client_id = self._get_client_id()
        try:
            req = urllib.request.Request(f"{base_url}/queue", method="GET")
            with opener.open(req, timeout=10) as resp:
                if resp.status != 200:
                    return False
                data = json.loads(resp.read().decode("utf-8"))
            for section in ("queue_running", "queue_pending"):
                for item in data.get(section, []):
                    # item 结构: [number, prompt_id, prompt, extra_data, ...]
                    if len(item) > 3 and isinstance(item[3], dict):
                        if str(item[3].get("client_id", "")) == client_id:
                            return True
            return False
        except Exception as e:
            logger.warning(f"{self.log_prefix} (ComfyUI) 队列检查异常，按无自己任务处理: {e}")
            return False

    def _cancel_own_task(self, base_url: str, prompt_id: str, opener: urllib.request.OpenerDirector) -> None:
        """从 ComfyUI 队列删除本机器人已提交但滞留的单个任务"""
        try:
            req = urllib.request.Request(
                f"{base_url}/queue",
                data=json.dumps({"delete": [prompt_id]}).encode("utf-8"),
                method="POST",
            )
            req.add_header("Content-Type", "application/json")
            with opener.open(req, timeout=10):
                logger.info(f"{self.log_prefix} (ComfyUI) 已删除滞留任务: {prompt_id[:8]}")
        except Exception as e:
            logger.warning(f"{self.log_prefix} (ComfyUI) 删除滞留任务失败: {prompt_id[:8]}: {e}")

    def _task_in_queue(self, base_url: str, prompt_id: str, opener: urllib.request.OpenerDirector) -> bool:
        """检查指定 prompt_id 是否仍滞留在 ComfyUI 队列中（排队或运行中）"""
        try:
            req = urllib.request.Request(f"{base_url}/queue", method="GET")
            with opener.open(req, timeout=10) as resp:
                if resp.status != 200:
                    return False
                data = json.loads(resp.read().decode("utf-8"))
            for section in ("queue_running", "queue_pending"):
                for item in data.get(section, []):
                    # item 结构: [number, prompt_id, prompt, extra_data, ...]
                    if len(item) > 1 and item[1] == prompt_id:
                        return True
            return False
        except Exception:
            return False

    def _make_request(
        self,
        prompt: str,
        model_config: Dict[str, Any],
        size: str = "",
        placeholders: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, str]:
        """通过 ComfyUI 工作流生成图片"""
        del size  # 绘图尺寸由工作流 JSON 决定，插件不插手
        self.last_artifact = None
        self.last_seed = None
        base_url = self._base_url_from_config(
            model_config.get("source", "runninghub-intl"),
            model_config.get("api_key", ""),
            model_config.get("local_url", ""),
        )
        workflow_name = model_config.get("model", "")

        # 构建 opener（局部使用，不污染全局）；代理与等待上限都取本模型配置
        opener, default_timeout = self._build_opener(model_config.get("wait_seconds", 120), model_config)

        # ---- 1. 定位工作流文件 ----
        if not workflow_name:
            return False, "未配置工作流文件名（model 字段）"

        if os.path.isabs(workflow_name):
            workflow_file = workflow_name
        else:
            workflow_file = self._resolve_workflow_file(workflow_name)

        if not os.path.exists(workflow_file):
            return False, f"工作流文件不存在: {workflow_file}"

        logger.info(f"{self.log_prefix} (ComfyUI) 加载工作流: {workflow_file}")

        try:
            with open(workflow_file, "r", encoding="utf-8") as f:
                workflow_template = f.read()
        except Exception as e:
            return False, f"读取工作流文件失败: {e}"

        # ---- 1.5 提交前去重检查 ----
        # 若队列中已有本机器人正在排队/运行的任务，说明上一次任务还没轮到，
        # 属于"排队中"而非"失败"，不应重复提交新任务（否则会滚雪球式堆积）。
        if self._queue_has_own_task(base_url, opener):
            logger.warning(
                f"{self.log_prefix} (ComfyUI) 队列中已有本机器人任务，跳过重复提交，等待已有任务完成"
            )
            # [QUEUED] 标记：表示"排队中而非失败"，上层检测到直接返回、不触发重试（防堆积）
            return False, "[QUEUED] 当前已有画图任务在排队，请稍候"

        # ---- 2. 替换占位符 ----
        # 插件只做桥梁：seed 每次随机（否则同一工作流反复出同一张图）；
        # 采样步数、引导强度等绘图细节已固化在工作流 JSON 的节点里，插件不再插手。
        seed = random.randint(1, 10_000_000_000)
        workflow_str = workflow_template.replace('"${seed}"', str(seed))

        # 用户提示词 → ${prompt}（兼容旧工作流中的 $prompt）
        encoded_prompt = json.dumps(prompt)[1:-1]
        workflow_str = workflow_str.replace("${prompt}", encoded_prompt)
        workflow_str = workflow_str.replace("$prompt", encoded_prompt)

        # 额外占位符（解密模型用：${latent} / ${latent_file} 文件名，${latent_path} 完整路径）
        placeholder_map = {
            str(key): str(value)
            for key, value in (placeholders or {}).items()
            if value is not None
        }
        for key, value in placeholder_map.items():
            workflow_str = workflow_str.replace("${" + key + "}", json.dumps(value)[1:-1])

        # ---- 3. 解析工作流 JSON ----
        try:
            workflow = json.loads(workflow_str)
        except json.JSONDecodeError as e:
            return False, f"工作流 JSON 解析失败: {e}"

        # 必须是 ComfyUI API 格式（节点字典带 class_type）；UI 画布格式无法直接提交
        if not isinstance(workflow, dict) or not any(
            isinstance(node, dict) and "class_type" in node for node in workflow.values()
        ):
            return False, "工作流 JSON 不是 API 格式（缺少 class_type 节点），请在 ComfyUI 中使用「导出 (API)」重新导出"

        # 2026-12-25：导出工作流里的 seed 常被固化成数字（没写 "${seed}" 占位符），
        # 同一提示词 + 同一 seed 会生成一模一样的图（重制时尤其明显）。
        # 这里统一把采样器的 seed/noise_seed 改成本次随机值，确保每次生成结果不同。
        for node in workflow.values():
            if not isinstance(node, dict):
                continue
            # 2026-12-25 D-22：RandomNoise 覆盖 SamplerCustom 系工作流的 noise_seed
            if str(node.get("class_type") or "") not in ("KSampler", "KSamplerAdvanced", "RandomNoise"):
                continue
            inputs = node.get("inputs")
            if not isinstance(inputs, dict):
                continue
            for seed_key in ("seed", "noise_seed"):
                if seed_key in inputs:
                    inputs[seed_key] = seed

        # 解密工作流：没有写 ${latent}/${latent_file} 占位符时，自动把 LoadLatent 的文件名换成当前 latent 文件
        latent_value = placeholder_map.get("latent")
        if latent_value and "${latent}" not in workflow_template and "${latent_file}" not in workflow_template:
            for node in workflow.values():
                if (
                    isinstance(node, dict)
                    and node.get("class_type") == "LoadLatent"
                    and isinstance(node.get("inputs"), dict)
                    and "latent" in node["inputs"]
                ):
                    node["inputs"]["latent"] = latent_value

        # ---- 5. 提交任务 ----
        self.last_seed = int(seed)
        logger.info(f"{self.log_prefix} (ComfyUI) 提交任务, seed={seed}, prompt={prompt[:60]}...")
        prompt_id, submit_error = self._queue_prompt_sync(base_url, workflow, opener)
        if not prompt_id:
            # ★ 2026-12-18：区分「连不上服务」「HTTP 报错」「服务已响应但拒收（HTTP 200 无任务号）」，
            #   旧文案一律报「请检查服务是否运行」，把 RunningHub 网关拒收误报成服务挂掉。
            return False, submit_error or "提交任务到绘图服务失败"

        logger.info(f"{self.log_prefix} (ComfyUI) 任务已提交, prompt_id={prompt_id}")

        # ---- 6. 轮询结果 ----
        output_image = self._poll_history_sync(base_url, prompt_id, opener, timeout=default_timeout)
        if not output_image:
            # ★ 2026-12-10：先分清「任务执行失败」与「轮询超时」。
            #   旧文案一律报「等待 ComfyUI 生成结果超时」，把 ComfyUI 的真实报错
            #   （节点缺失 / 模型文件不在 / 自定义节点 import 失败）全吞成了"超时"
            #   ⇒ 用户按"超时"去调超时参数 = 白调。
            exec_error = self._history_error(base_url, prompt_id, opener)
            if exec_error:
                logger.error(
                    f"{self.log_prefix} (ComfyUI) 任务执行失败, prompt_id={prompt_id}: {exec_error}"
                )
                return False, f"ComfyUI 任务执行失败：{exec_error}"
            # 轮询超时后，检查该任务是否仍滞留于队列（还在排队/运行，而非失败）
            if self._task_in_queue(base_url, prompt_id, opener):
                # 任务还在队列里慢慢跑，非系统失败——不判为失败，避免上层重试重复提交
                logger.warning(
                    f"{self.log_prefix} (ComfyUI) 任务 {prompt_id[:8]} 仍在队列中运行，非失败；"
                    f"清理该滞留任务后返回排队等待提示"
                )
                self._cancel_own_task(base_url, prompt_id, opener)
                return False, "[QUEUED] 当前画图任务仍在排队/运行，请稍后再试"
            return False, "等待 ComfyUI 生成结果超时"

        logger.info(f"{self.log_prefix} (ComfyUI) 生成完成, filename={output_image.filename}")

        # ---- 7. 下载产物（图片或 latent 文件）----
        image_b64 = self._download_image_sync(base_url, output_image, opener, prompt_id=prompt_id)
        kind = "latent" if self._is_latent_filename(output_image.filename) else "image"
        self.last_artifact = self._artifact_meta(output_image.filename, kind)

        logger.info(
            f"{self.log_prefix} (ComfyUI) {'latent 文件' if kind == 'latent' else '图片'}下载成功, "
            f"filename={output_image.filename}, base64 长度: {len(image_b64)}"
        )
        return True, image_b64

    # ================================================================
    #  辅助方法
    # ================================================================

    def _queue_prompt_sync(
        self, base_url: str, workflow: dict, opener: urllib.request.OpenerDirector
    ) -> Tuple[Optional[str], str]:
        """同步提交工作流到 ComfyUI，返回 (prompt_id, 失败原因)。

        失败原因分三类，不再笼统说「请检查服务是否运行」：
        - 连不上服务（网络/代理/服务未启动）→ 「无法连接绘图服务（异常类型: 详情）」
        - 服务返回非 200 → 「绘图服务返回 HTTP <状态码>：<响应摘要>」
        - 服务返回 200 但没有 prompt_id（RunningHub 网关拒收时就是 200 + 空 JSON）→
          「绘图服务已响应但拒绝任务（HTTP 200，无任务号）：<响应摘要>」
        """
        url = f"{base_url}/prompt"
        payload = json.dumps({"prompt": workflow, "client_id": self._get_client_id()}).encode("utf-8")
        req = urllib.request.Request(url, data=payload, method="POST")
        req.add_header("Content-Type", "application/json")

        def _snippet(raw: bytes, limit: int = 200) -> str:
            text = raw.decode("utf-8", "replace").strip().replace("\n", " ")
            return text[:limit] + ("…" if len(text) > limit else "")

        try:
            with opener.open(req, timeout=30) as resp:
                raw = resp.read()
                status = int(getattr(resp, "status", 200) or 200)
                if status != 200:
                    snippet = _snippet(raw)
                    logger.error(
                        f"{self.log_prefix} (ComfyUI) 提交任务失败, status={status}, body={snippet}"
                    )
                    return None, f"绘图服务返回 HTTP {status}：{snippet or '空响应'}"
                try:
                    data = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    snippet = _snippet(raw)
                    logger.error(
                        f"{self.log_prefix} (ComfyUI) 提交任务响应不是 JSON, status={status}, body={snippet}"
                    )
                    return None, f"绘图服务响应异常（HTTP {status}，非 JSON）：{snippet or '空响应'}"
                prompt_id = data.get("prompt_id") if isinstance(data, dict) else None
                if prompt_id:
                    return str(prompt_id), ""
                snippet = _snippet(raw)
                log_id = ""
                try:
                    log_id = str(resp.headers.get("EO-LOG-UUID", "") or "")
                except Exception:
                    pass
                logger.error(
                    f"{self.log_prefix} (ComfyUI) 提交任务被服务拒绝: status={status}, body={snippet}"
                    + (f", EO-LOG-UUID={log_id}" if log_id else "")
                )
                return (
                    None,
                    f"绘图服务已响应但拒绝任务（HTTP {status}，无任务号）：{snippet or '空响应'}",
                )
        except urllib.error.HTTPError as e:
            try:
                raw = e.read()
            except Exception:
                raw = b""
            snippet = _snippet(raw)
            logger.error(
                f"{self.log_prefix} (ComfyUI) 提交任务失败, status={e.code}, body={snippet}"
            )
            return None, f"绘图服务返回 HTTP {e.code}：{snippet or '空响应'}"
        except Exception as e:
            logger.error(f"{self.log_prefix} (ComfyUI) 提交任务异常: {e}")
            return None, f"无法连接绘图服务（{type(e).__name__}: {e}）"

    def _poll_history_sync(self, base_url: str, prompt_id: str, opener: urllib.request.OpenerDirector, timeout: int = 600) -> Optional[ComfyOutputImage]:
        """同步轮询 ComfyUI history，等待任务完成并返回输出图片定位信息。

        timeout <= 0 表示不设等待上限（对应「出图等待上限=0 无限制」）。
        """
        url = f"{base_url}/history/{prompt_id}"
        start = time.time()
        unlimited = not timeout or timeout <= 0

        while unlimited or time.time() - start < timeout:
            try:
                req = urllib.request.Request(url, method="GET")
                with opener.open(req, timeout=10) as resp:
                    if resp.status == 200:
                        history = json.loads(resp.read().decode("utf-8"))
                        if prompt_id in history:
                            return self._extract_output_image(history[prompt_id])
            except Exception:
                pass  # 网络抖动，继续轮询
            time.sleep(1)

        logger.error(f"{self.log_prefix} (ComfyUI) 轮询超时 ({timeout}s)")
        return None

    def _history_error(
        self,
        base_url: str,
        prompt_id: str,
        opener: urllib.request.OpenerDirector,
    ) -> str:
        """从 ``/history`` 里读出 ComfyUI 的**真实失败原因**（读不到 ⇒ 空串）。

        ★ 2026-12-10：轮询在 history 里找到条目、却取不出图时，这里能区分两种情况：
        ① 任务**执行失败**（``status.status_str == "error"``，messages 里有
           ``execution_error``）—— 立刻就能拿到真实原因；
        ② 任务没失败，只是 history 里还没这条（真的在跑/超时）—— 返回空串，
           交回上层按原来的「超时」分支处理。

        实测样例（RunningHub 中国版 Z-Image Turbo）：节点 ``VAELoader`` 加载自定义
        节点 ``ComfyUI_LayerStyle_Advance`` 时报
        ``ImportError: attempted relative import with no known parent package``
        ⇒ 任务 1 秒内就失败 ⇒ 旧文案却报「等待 ComfyUI 生成结果超时」。
        """
        try:
            req = urllib.request.Request(f"{base_url}/history/{prompt_id}", method="GET")
            with opener.open(req, timeout=10) as resp:
                if resp.status != 200:
                    return ""
                history = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"{self.log_prefix} (ComfyUI) 读 history 失败: {exc}")
            return ""
        if not isinstance(history, dict):
            return ""
        entry = history.get(prompt_id)
        if not isinstance(entry, dict):
            return ""
        status = entry.get("status")
        if not isinstance(status, dict):
            return ""
        status_str = str(status.get("status_str") or "").strip()
        if status_str in {"success", ""}:
            # 跑完了但没出图（没有 outputs）：**不是**执行失败 ⇒ 交回上层按超时处理
            return ""
        parts: List[str] = []
        for message in status.get("messages") or []:
            if not isinstance(message, list) or len(message) < 2:
                continue
            if str(message[0] or "") != "execution_error":
                continue
            detail = message[1] if isinstance(message[1], dict) else {}
            node = str(detail.get("node_name") or "")
            exc_type = str(detail.get("exception_type") or "")
            exc_msg = str(detail.get("exception_message") or "")
            head = f"节点 {node}" if node else "未知节点"
            if exc_type:
                head = f"{head} {exc_type}"
            parts.append(f"{head}: {exc_msg}" if exc_msg else head)
        if not parts:
            parts.append(status_str)
        return "；".join(parts)

    @staticmethod
    def _extract_output_image(task_data: dict) -> Optional[ComfyOutputImage]:
        """从 history 条目中提取第一张图片/产物的文件名、子目录和文件类型。

        优先取图片节点（``images``）；只有完全没有图片输出时才取 SaveLatent 的
        ``latents``。这样工作流同时输出图片和 latent 时按「有图片」处理，不会误触发解密。
        """
        outputs = task_data.get("outputs", {})
        if not isinstance(outputs, dict):
            return None
        for key in ("images", "latents"):
            for node_output in outputs.values():
                if not isinstance(node_output, dict):
                    continue
                items = node_output.get(key)
                if not isinstance(items, list):
                    continue
                for image in items:
                    if not isinstance(image, dict):
                        continue
                    filename = image.get("filename")
                    subfolder = image.get("subfolder", "")
                    image_type = image.get("type", "output")
                    if (
                        isinstance(filename, str) and filename
                        and isinstance(subfolder, str)
                        and isinstance(image_type, str) and image_type in {"output", "temp", "input"}
                    ):
                        return ComfyOutputImage(filename, subfolder, image_type)
        return None

    @classmethod
    def _encode_output_image(cls, raw: bytes, filename: str = "") -> str:
        """验证实际产物内容；HTTP 200 的 JSON 错误体不能被当成 base64 结果。

        图片走 PIL 校验；``.latent`` 是二进制张量/加密文件，不做图片解码，
        仅检查非空与大小上限后原样转 base64。
        """
        try:
            error = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            error = None
        if isinstance(error, dict):
            raise ValueError(f"下载响应为 JSON：code={error.get('code')!r}, msg={error.get('msg', '')!r}")
        if not raw:
            raise ValueError("下载响应为空")
        if cls._is_latent_filename(filename):
            if len(raw) > cls.MAX_LATENT_BYTES:
                raise ValueError(f"latent 文件超过 {cls.MAX_LATENT_BYTES // (1024 * 1024)} MB 上限")
            return base64.b64encode(raw).decode("ascii")
        try:
            with Image.open(io.BytesIO(raw)) as image:
                if image.format not in {"PNG", "JPEG", "GIF", "WEBP"}:
                    raise ValueError(f"不支持的图片格式: {image.format}")
                image.verify()
            # verify 检查容器；解码检查 JPEG 等格式的截断像素数据。
            with Image.open(io.BytesIO(raw)) as image:
                image.load()
        except (OSError, ValueError, SyntaxError) as exc:
            raise ValueError("下载响应不是有效的 PNG/JPEG/GIF/WebP 图片") from exc
        return base64.b64encode(raw).decode("ascii")

    def _download_output_url(self, url: str, opener: urllib.request.OpenerDirector, filename: str = "") -> str:
        """下载并验证一个产物（图片或 latent 文件）；所有调用均在客户端工作线程内完成。"""
        with opener.open(urllib.request.Request(url, method="GET"), timeout=30) as response:
            if response.status != 200:
                raise ValueError(f"产物下载 HTTP 状态: {response.status}")
            headers = getattr(response, "headers", None)
            length = headers.get("Content-Length") if headers is not None else None
            if length and str(length).isdigit() and int(length) > _MAX_REMOTE_DOWNLOAD_BYTES:
                raise ValueError("产物下载响应过大（超过 64 MB 上限）")
            raw = response.read(_MAX_REMOTE_DOWNLOAD_BYTES + 1)
            if len(raw) > _MAX_REMOTE_DOWNLOAD_BYTES:
                raise ValueError("产物下载响应过大（超过 64 MB 上限）")
            return self._encode_output_image(raw, filename)

    @staticmethod
    def _runninghub_proxy(base_url: str) -> Optional[Tuple[str, str]]:
        """仅对 RunningHub 官方 HTTPS 代理启用产物接口，返回 origin 和代理密钥。"""
        parsed = urlsplit(base_url)
        if parsed.scheme != "https" or parsed.hostname not in {
            "runninghub.ai", "www.runninghub.ai", "runninghub.cn", "www.runninghub.cn",
        }:
            return None
        parts = parsed.path.strip("/").split("/")
        if len(parts) != 2 or parts[0] != "proxy" or not parts[1]:
            return None
        return urlunsplit((parsed.scheme, parsed.netloc, "", "", "")), unquote(parts[1])

    def _download_runninghub_output(
        self, proxy: Tuple[str, str], image: ComfyOutputImage,
        prompt_id: str, opener: urllib.request.OpenerDirector,
    ) -> str:
        """通过 RunningHub 当前任务的产物直链取图，不重新提交工作流。"""
        origin, api_key = proxy
        request = urllib.request.Request(
            f"{origin}/task/openapi/outputs",
            data=json.dumps({"apiKey": api_key, "taskId": prompt_id}).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with opener.open(request, timeout=15) as response:
            if response.status != 200:
                raise ValueError(f"RunningHub 产物接口 HTTP 状态: {response.status}")
            result = json.loads(response.read())
        if not isinstance(result, dict):
            raise ValueError("RunningHub 产物接口必须返回 JSON 对象")
        if result.get("code") != 0:
            raise ValueError(f"RunningHub 产物接口：code={result.get('code')!r}, msg={result.get('msg', '')!r}")
        if not isinstance(result.get("data"), list):
            raise ValueError("RunningHub 产物接口未返回文件列表")
        candidates: Dict[str, str] = {}
        for item in result["data"]:
            if not isinstance(item, dict) or not isinstance(item.get("fileUrl"), str):
                continue
            file_url = item["fileUrl"]
            parsed = urlsplit(file_url)
            if parsed.scheme not in {"https", "http"} or not parsed.netloc:
                continue
            if not _remote_download_url_safe(file_url):
                continue
            file_type = str(item.get("fileType", "")).lower().lstrip(".")
            filename = unquote(parsed.path).rsplit("/", 1)[-1]
            extension = filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
            is_latent = extension == self.LATENT_EXTENSION.lstrip(".") or file_type in self.LATENT_FILE_TYPES
            if not is_latent:
                if file_type and file_type not in self.IMAGE_FILE_TYPES:
                    continue
                if not file_type and extension not in self.IMAGE_EXTENSIONS:
                    continue
            candidates[file_url] = str(item.get("fileName") or filename)
        matches = [url for url, filename in candidates.items() if filename == image.filename]
        if len(matches) == 1:
            target = matches[0]
        elif not matches and len(candidates) == 1:
            target = next(iter(candidates))
        else:
            raise ValueError(f"RunningHub 产物无法唯一匹配文件 {image.filename!r}（候选 {len(candidates)} 个）")
        return self._download_output_url(target, opener, image.filename)

    def _download_image_sync(
        self, base_url: str, image: ComfyOutputImage,
        opener: urllib.request.OpenerDirector, *, prompt_id: str,
    ) -> str:
        """验证 /view 响应并适配 RunningHub；失败只重试取图，禁止再次生图。"""
        query = urlencode({"filename": image.filename, "subfolder": image.subfolder, "type": image.image_type})
        view_url = f"{base_url}/view?{query}"
        proxy = self._runninghub_proxy(base_url)
        is_latent = self._is_latent_filename(image.filename)
        label = "latent 文件" if is_latent else "图片"
        errors: Dict[str, str] = {}
        for attempt in range(2):
            try:
                return self._download_output_url(view_url, opener, image.filename)
            except Exception as exc:
                errors["/view"] = str(exc)
            if proxy:
                try:
                    return self._download_runninghub_output(proxy, image, prompt_id, opener)
                except Exception as exc:
                    errors["RunningHub 产物"] = str(exc)
            # 地址可能含密钥；错误日志和对外提示都必须去掉它。
            detail = "; ".join(f"{source}: {error}" for source, error in errors.items()).replace(base_url, "[ComfyUI]")
            if proxy:
                detail = detail.replace(proxy[1], "[redacted]")
            logger.warning("%s (ComfyUI) %s获取失败（第 %s 次）：%s", self.log_prefix, label, attempt + 1, detail[:500])
            if attempt == 0:
                time.sleep(1)
        raise NonRetryableError(f"ComfyUI 任务 {prompt_id} 已生成，{label}获取失败：{detail[:500]}；不会自动重新提交生图任务")
