# FusionStitch

GoPro Fusion 360 素材 → 拼接、調色、轉檔成可以上 YouTube 的 360 影片（Windows，NVIDIA GPU）。

## 發新版
1. 改 `app/core.py` 的 `APP_VERSION`，在 `app/CHANGELOG.json` 最上面加一筆（version、date、title、items）。
2. 推到 `main` → GitHub Actions 自動打包、自我測試，放到 Releases（標籤 `v<版本>`；同一版發過就不重發）。
3. 程式開著的電腦：1 分鐘～6 小時內會提示有新版（或在「線上更新」／手機「版本與更新」按 ☁ 檢查更新），按「更新」才會下載。

不換 EXE：`build/launcher.py` 的 `LAUNCHER_VERSION` 固定 3（雲端打包會擋）。所以新程式只能用 `build/_deps.py` 列的模組。

## 檢查
雲端打包會自己跑，不過就不發。在自己這邊先跑（Python 3.11 以上，`pip install PySide6 numpy opencv-python-headless scipy psutil moderngl glcontext certifi`，要有 `ffmpeg`、`ffprobe`）：
```
python tools/selfcheck.py        名字打錯、方法放錯地方
python tools/hscheck.py          跨程式握手的規則
python tools/dispatchcheck.py    效能調度：先停、放行、馬上停、斷線、搬檔、總覽（約 4 分鐘）
python tools/byecheck.py         Windows 關機時收工
python tools/rehearse.py <舊 commit>          演練熱更新（只在自己這邊跑）
python tools/realsched.py <TikLive 資料夾>    接真的調度程式（只在自己這邊跑）
```
跑完 `git checkout -- LOG`：測試會寫到 `LOG/`，不要提交。

## Release 檔案
| 檔案 | 用途 |
|---|---|
| `FS_V<版本>_Update.zip` | 程式更新包（熱更新，轉檔不中斷） |
| `FS_Shell_L<n>.zip` | EXE 外殼（FusionStitch.exe＋_internal），平常用不到 |
| `FusionStitch_Full_V<版本>.zip` | 第一次安裝（FFmpeg 已經在裡面） |
| `FS_SetupCheck.zip` | 安裝檢查（雙擊看缺什麼） |
| `update.json` | 版本、啟動器版本、下載網址、SHA-256、更新說明 |

## 資料夾
```
FusionStitch\FusionStitch.exe, _internal\   啟動器（雲端打包）
FusionStitch\app\                          程式（更新只換這裡）
FusionStitch\UPDATE\                       放更新包，下次開程式套用
FusionStitch\Package\  LOG\  app_backup\   設定／佇列、紀錄、更新前備份
FusionStitch\tools\ffmpeg\                 ffmpeg.exe、ffprobe.exe（NVENC）
```
