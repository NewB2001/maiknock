@echo off
chcp 936 >nul
title 聊天室数据库瘦身
echo.
echo ============================================
echo   聊天室数据库瘦身（只缩文件，不删记录）
echo ============================================
echo.
echo 建议先把麦麦关掉再运行，避免撞上正在写数据。
echo 不关也能试，失败的话关掉麦麦再双击一次就行。
echo.
pause
echo.
echo 正在整理，请稍候...
echo.
py -3 -c "import sqlite3,os; p=r'E:\Softw\MaiBot\maichat\chatroom.db'; b=round(os.path.getsize(p)/1048576,2); c=sqlite3.connect(p,timeout=15); c.execute('PRAGMA busy_timeout=15000'); free=c.execute('PRAGMA freelist_count').fetchone()[0]; c.execute('VACUUM'); c.execute('PRAGMA wal_checkpoint(TRUNCATE)'); c.close(); a=round(os.path.getsize(p)/1048576,2); print('整理前:',b,'MB  整理后:',a,'MB  清掉空页:',free)"
if errorlevel 1 (
  echo.
  echo 整理失败。多半是麦麦还在用这个库，关掉麦麦后重新双击本脚本。
) else (
  echo.
  echo 整理完成。聊天记录一个字都没动，只是文件变小了。
)
echo.
pause
