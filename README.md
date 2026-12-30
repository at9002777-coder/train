# 台鐵查票與訂位助手

用 Python 和 Chromium 操作台鐵官網，定時查詢符合條件的直達車，每次訂一張全票，累計達到目標後停止。取得訂票代碼後會完成「全票 → 車站窗口／超商付款方式 → 最終未付款頁」，**不自動付款或取消車票**。

用 `--from`、`--to` 選出發站與抵達站，目前可選 **員林（3390）、彰化（3360）、板橋（1020）、斗六（3470）**，預設員林→板橋；要新增車站，在 `tra_helper.py` 的 `STATIONS` 加一行；可設定日期、出發時段、車種與累計張數（**最多 2 張**）。支援選用 OpenRouter 圖片驗證碼辨識，互動式驗證或結果不明時暫停。

## 環境與相容性

需要 Python **3.10 以上**、可顯示 Chromium 視窗的桌面環境及互動式終端。這份版本保留原訂票程式，只補安裝文件與依賴清單。

| 環境 | 狀態與安裝方式 |
|---|---|
| Arch Linux 桌面 | 已實測；可使用系統 Chromium 或 Playwright Chromium。實測 Python 3.14.6、Playwright 1.63.0 |
| Ubuntu／Debian 桌面 | 提供 Playwright 瀏覽器及系統依賴安裝方式；本專案尚未在這些系統實測 |
| macOS | 原程式使用 Unix 檔案鎖，具備相應介面；可嘗試 Playwright Chromium，但本專案尚未實測 |
| Windows 10／11 原生 Python | 已加入支援（檔案鎖改用 `msvcrt`、紀錄改存 `%LOCALAPPDATA%`、補 `tzdata`）；自動測試在 Linux 執行，**尚未在 Windows 實機完整訂票** |
| Windows WSL2 | 建議改用上列原生 Windows 方式；WSL 需 GUI 支援才能顯示訂票視窗 |
| 無桌面的伺服器／容器 | 不是現成支援的使用方式；腳本固定開啟可見瀏覽器，也可能需要本人操作驗證 |

Playwright 的系統支援範圍不等於本腳本已完成跨平台驗證。瀏覽器版本與系統需求請參考 [官方安裝文件](https://playwright.dev/python/docs/intro#system-requirements)；瀏覽器下載和 Linux 依賴指令見 [官方瀏覽器文件](https://playwright.dev/python/docs/browsers)。

## 安裝

先安裝 Git、Python 和 venv 支援，再下載專案：

```bash
git clone https://github.com/kzzz-jpg/train.git
cd train/tra_helper
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r ../requirements.txt
```

`requirements.txt` 固定這次實測的 Playwright 版本；無需 OpenAI SDK、OpenRouter SDK 或 pytest。

接著依作業系統選一種瀏覽器安裝方式。

### Arch Linux

系統套件可先安裝：

```bash
sudo pacman -S --needed git python python-pip chromium
```

上述 venv 安裝完成後，可用 `--browser /usr/bin/chromium` 執行。若要跑本專案的完整測試，還需安裝測試使用的 Playwright Chromium：

```bash
python -m playwright install chromium
```

Arch 不適用下方 Debian／Ubuntu 的 `apt` 套件指令。

### Ubuntu／Debian

建立 venv 前，先安裝基本套件：

```bash
sudo apt update
sudo apt install git python3 python3-venv python3-pip
```

完成上方 venv 與 pip 步驟後，安裝 Playwright Chromium 及其 Linux 依賴（系統依賴安裝可能需要管理員權限）：

```bash
python -m playwright install --with-deps chromium
```

### macOS

先準備 Python 3.10 以上和 Git，執行上方 venv 與 pip 步驟，再下載瀏覽器：

```bash
python -m playwright install chromium
```

macOS 的安裝指令供嘗試使用；目前沒有完整訂票實測紀錄。

### Windows 10／11

1. 從 [python.org](https://www.python.org/downloads/windows/) 安裝 Python 3.10 以上，安裝時勾選「Add python.exe to PATH」。
2. 解壓縮專案後，在 `train-main\tra_helper` 資料夾開啟 PowerShell（資料夾空白處 Shift＋右鍵 →「在這裡開啟 PowerShell 視窗」）。
3. 依序執行：

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r ..\requirements.txt
python -m playwright install chromium
```

若 `Activate.ps1` 出現「已停用指令碼執行」，先執行一次 `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` 再啟用；或改用命令提示字元（cmd）執行 `.venv\Scripts\activate.bat`。

Windows 沒有預設的 `chromium` 指令，程式會自動改用 Playwright 下載的 Chromium；已安裝 Chrome 也可加 `--channel chrome`。PowerShell 的換行符號是反引號 `` ` ``，不是 `\`，建議把下方範例參數寫成同一行：

```powershell
python tra_helper.py --date 2026/09/28 --start 10:00 --end 18:00 --target-tickets 2 --interval 10 --captcha-ocr
```

預先設定 API key：`$env:OPENROUTER_API_KEY = "..."`（只在該視窗有效）。Windows 沒有桌面通知，完成訂位時只在終端顯示並發出提示音。

## 執行

以下指令都在 `train/tra_helper` 目錄、啟用 venv 後執行。**日期請改成實際乘車日期**；範例保留此次使用的 2026/09/28，過期後不可直接照抄。執行會產生真實訂位。

員林到板橋，10:00～18:00 出發，最多累計兩張，啟用圖片驗證碼辨識：

```bash
python tra_helper.py \
  --date 2026/09/28 \
  --start 10:00 --end 18:00 \
  --target-tickets 2 \
  --interval 10 \
  --captcha-ocr
```

程式會隱藏輸入 OpenRouter API key，再要求輸入身分證／護照號碼。未加 `--captcha-ocr` 時不需要 API key，遇到驗證交由本人操作。也可預先設定 `OPENROUTER_API_KEY` 環境變數；程式不自動讀取 `.env` 檔。

預設會使用 PATH 中的 `chromium`；找不到時才使用 Playwright 下載的 Chromium。若想明確使用 Playwright Chromium，在執行參數加 `--browser ''`。使用系統瀏覽器則指定 `--browser /usr/bin/chromium`；已安裝 Google Chrome 時也可使用 `--channel chrome`。

只查票、不自動選車訂位：

```bash
python tra_helper.py --date 2026/09/28 --start 10:00 --end 18:00 --no-auto-book
```

只想訂一張，將 `--target-tickets 2` 改成 `--target-tickets 1`。

### 常用參數

| 參數 | 說明／預設值 |
|---|---|
| `--date YYYY/MM/DD` | 乘車日；程式內建舊預設 `2026/09/28`，請每次明確指定 |
| `--from 彰化` | 出發站：`員林`、`彰化`、`板橋`、`斗六`；預設員林 |
| `--to 斗六` | 抵達站，選項同上；預設板橋（舊參數 `--destination` 仍可用） |
| `--start HH:MM --end HH:MM` | 出發時段；整點或半點，結束必須晚於開始；預設 10:00～16:00 |
| `--target-tickets N` | 同日期路線累計 1～2 張，預設 1；包含本機已保存的完成訂位，超過 2 會直接拒絕執行 |
| `--interval N` | 查詢 POST 最小間隔秒數，最低及預設 10；頁面耗時可能使間隔更長 |
| `--max-attempts N` | 查詢次數上限；預設 0 代表不設次數上限，仍受停止條件限制 |
| `--no-auto-book` | 只自動查詢；預設會自動選車、訂位 |
| `--types LIST` | 逗號分隔：`3000,taroko,puyuma,tzechiang,chukuang,fuhsing`；預設全選 |
| `--train-no LIST` | 只訂指定車次，多個用逗號分隔，例如 `152,156`；車次的出發時間仍須落在 `--start`～`--end` 之內。其他車次有票但指定車次沒有時，繼續查詢 |
| `--no-allow-seat-change` | 不接受同班車中途換座；預設接受 |
| `--passport` | 改用護照號碼欄位 |
| `--captcha-ocr` | 使用 OpenRouter 辨識英數字圖片；預設關閉 |
| `--captcha-model MODEL_ID` | 模型 ID；也可透過 `TRA_CAPTCHA_MODEL` 設定 |
| `--captcha-timeout N` | 單次辨識逾時秒數，預設 20，範圍 1～60 |
| `--browser PATH` | 指定 Chromium 執行檔；空字串選 Playwright Chromium |
| `--channel chrome` | 使用已安裝的 Chrome；優先於 `--browser` |

全部參數：`python tra_helper.py --help`。

### 操作與停止

在原執行終端輸入命令並按 Enter：

| 命令 | 功能 |
|---|---|
| `p` | 暫停自動操作 |
| `c` | 從已知安全狀態繼續；結果不明或已強制停止時不會重送 |

未使用 `--captcha-ocr` 時，出現驗證碼會發出提示音、把瀏覽器叫到前面並把游標放進驗證碼欄位。在瀏覽器輸入驗證碼並按網頁上的按鈕送出後，程式會自動接續查詢或訂位，**不用再輸入 `c`**。
| `q` | 停止腳本並關閉瀏覽器；**不取消已訂的票** |
| `d` | 匯出介面路徑、欄位名稱與回應狀態，供排查 |
| `n` | 只有本人確定畫面是無票結果時，學習該錯誤框的完整文字 |

每張訂位完成會顯示訂票代碼、目前累計張數並通知。達到目標、到達乘車時段結束、驗證失敗、網站限制或結果不明時停止自動操作。無票時才持續查詢；「查到可選車次」或「送出訂位」都不代表已訂到票。

## 訂位紀錄與續跑

紀錄放在 `$XDG_STATE_HOME/tra-ticket-helper`；未設定時，Linux／macOS 為 `~/.local/state/tra-ticket-helper`，Windows 為 `%LOCALAPPDATA%\tra-ticket-helper`（通常是 `C:\Users\使用者名稱\AppData\Local\tra-ticket-helper`），不在 Git 倉庫內。

- 員林→板橋：`YYYYMMDD-3390-1020.json`，第二張為 `YYYYMMDD-3390-1020-order-2.json`。
- 其他路線以「出發站碼-抵達站碼」命名，例如彰化→斗六為 `YYYYMMDD-3360-3470.json`；每條路線各自計算 2 張上限。
- 舊版彰化出發的紀錄（`-3360-` 開頭）不會被計入，也不會被覆寫。
- `pending` 代表已準備送出／送出但結果未確認；不可當作成功或失敗。
- `booked` 代表已取得訂票代碼；`ui_stage: complete` 才代表票種與未付款最終頁確認完成。
- `--target-tickets 2` 是包含既有完成紀錄在內的 **總共兩張**，不是每次啟動多訂兩張。
- 每次訂一張，可重複同班車，不保證相鄰座位或同車廂。選車以當頁最早符合時段的直達一般座為準。
- 有未確認結果或未完成票種的紀錄會阻止續跑。先到官網查明結果；不要直接刪除紀錄重訂。
- 自行取消車票後，本機紀錄不會自動同步，也不會自動補訂。確認已取消後，才手動封存對應紀錄。

付款、取票與取消請到台鐵官網自行處理。已訂票的代碼與車次只存在本機紀錄及執行終端，不隨原始碼上傳。

## 驗證碼與資料

預設模型為 `qwen/qwen3-vl-235b-a22b-instruct`，經 OpenRouter 呼叫。只傳送當頁已載入的驗證碼圖片，不傳整頁截圖、身分證、Cookie 或網站 token。每個查詢／訂位步驟最多辨識一次；回覆不合格式、模型拒絕、服務錯誤或驗證失敗時暫停，不保證辨識成功。

API key 與身分證不寫進程式或訂位紀錄。正常執行不保存驗證碼圖片；只有明確加入 `--ocr-diagnostics DIR` 時才保存圖片及答案。此選項限排查使用，資料不要提交 Git。

## 常見問題

- **找不到 Chromium 執行檔**：確認 venv 已啟用，執行 `python -m playwright install chromium`，再用 `--browser ''` 指定 Playwright 版本。
- **缺少 Linux 系統函式庫**：在 Playwright 支援的 Debian／Ubuntu 執行 `python -m playwright install --with-deps chromium`；Arch 使用系統套件安裝 Chromium。
- **視窗開不起來**：確認有桌面／GUI、DISPLAY 或 Wayland 環境。這個版本沒有無頭搶票模式。
- **Windows 出現 `fcntl` 或 `getuid` 錯誤**：代表仍在使用舊版程式，請改用已加入 Windows 支援的版本。
- **Windows 出現 `No time zone found with key Asia/Taipei`**：重新執行 `python -m pip install -r ..\requirements.txt` 安裝 `tzdata`。
- **顯示已有訂位紀錄**：先查官網訂票紀錄，核對是否已成功、已取消，或票種流程未完成。
- **`ERR_BLOCKED_BY_CLIENT`**：可能是本程式因限流、防重複或停止條件攔截請求，請查看終端原因，不代表台鐵網站必然故障。
- **一般瀏覽器不出驗證，腳本卻出現**：腳本另開新的瀏覽器工作階段；網站的背景驗證可能作出不同判定，仍需完成當頁驗證。
- **網頁結構改變／未知錯誤**：停止並檢查畫面；此版本只自動處理已觀察的流程。

## 測試與檔案

在 `tra_helper` 目錄啟用 venv 後執行：

```bash
python -m playwright install chromium
python -m unittest discover -p 'test_*.py' -v
```

測試使用本機頁面或假瀏覽器，不呼叫真實 LLM API，也不建立真實訂位。這個版本共 55 項測試，涵蓋跨平台檔案鎖與紀錄路徑、限流、驗證碼、防重複、員林→板橋路線、指定車次、人工驗證碼自動接續、累計兩張上限及票種流程。

| 檔案 | 內容 |
|---|---|
| `tra_helper/tra_helper.py` | 查詢、訂位、票種與本機紀錄 |
| `tra_helper/captcha_ocr.py` | 圖片擷取與 OpenRouter 辨識 |
| `tra_helper/test_*.py` | 本機與離線測試 |
| `requirements.txt` | 已實測的 Python 套件版本 |
| [流程與介面筆記](tra_helper/README.md) | 詳細的網站行為與故障判定 |
