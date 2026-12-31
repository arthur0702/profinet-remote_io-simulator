# Daudin GFND-Series PROFINET IO 模擬器

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://opensource.org/licenses/MIT)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-green.svg)](https://www.python.org/)

專為 **Daudin iO-GRID NEMO（GFND-1A1A / GFND-1A3A / GFND-3A3A）** 打造的純 Python PROFINET IO 裝置端模擬器，設計目標為配合 **三菱電機 PLC PROFINET 主站模組（RJ71PN92）** 進行離線整合測試與自動化驗證。

---

## 功能說明

* **支援設備型號（直接解析官方 GSDML）**：
  * **GFND-1A1A**：32 點數位輸入（Sink / NPN，Cyclic Input 4 Bytes）
  * **GFND-1A3A**：16 點數位輸入 + 16 點數位輸出（Cyclic Input 2 Bytes / Output 2 Bytes）
  * **GFND-3A3A**：32 點數位輸出（Sink / NPN，Cyclic Output 4 Bytes）
* **PROFINET IO 協定支援**：
  * **DCP**：支援 `Identify`（All / NameOfStation / DeviceID）、`Get`、`Set`（IP、Station Name、Signal 閃燈、ResetToFactory）。
  * **DCE/RPC Context Manager (UDP 34964)**：支援 `Connect`、`Read`（含 I&M0 `0xAFF0`）、`Write`、`Control`（`ParameterEnd` 並回送 `ApplicationReady`）、`Release`。
  * **RT_CLASS_1 (EtherType `0x8892`)**：週期性 Cyclic Input/Output 交換、IOPS/IOCS 狀態與通訊逾時 Watchdog。
* **雙模式傳輸架構**：
  * **Virtual Mode（虛擬交換器）**：無需實體網卡與管理員權限，即可進行本機開發與端到端單元測試。
  * **Real NIC Mode（Npcap L2）**：透過 Scapy + Npcap 綁定實體網卡，直接與三菱 `RJ71PN92` 連線。
* **Web GUI 即時控制面板**：
  * 即時監控 32 點 DI/DO 與硬體 LED（PWR / SYS / ALM / COM）。
  * 支援網頁即時注入 DI（單點或 Hex Mask）、設定 Station Name / IP、設定 Watchdog FSV 安全輸出值與 DO→DI 延遲閉迴路（Loopback）。

---

## 安裝步驟

### 1. 環境需求
* **Python**：3.10 或以上版本
* **Windows 實體連線額外需求**：安裝 [Npcap](https://npcap.com/)（勾選 *Install Npcap in WinPcap API-compatible Mode*）

### 2. 安裝相依套件
```powershell
pip install pyyaml scapy psutil
```

---

## 執行步驟

### 方式 A：使用 Windows 一鍵啟動腳本（推薦）
雙擊執行 `start_sim.bat`，依畫面選單選擇模式：
* `[1]` **Virtual Mode**：以 `configs\devices.yaml` 啟動虛擬設備並自動開啟 Web 控制面板（`http://127.0.0.1:8080/`）。
* `[2]` **Real NIC Mode for RJ71PN92**：列出本機網卡編號，輸入數字選擇網卡後啟動 Npcap L2 模式（建議以**系統管理員身分**執行）。
* `[3]` **Run Unit & Integration Tests**：執行自動化測試套件。

### 方式 B：使用 CLI 指令啟動
* **啟動多台設備（虛擬模式）**：
  ```powershell
  python main.py --config configs\devices.yaml --web-port 8080
  ```
* **連接實體三菱 RJ71PN92（單台指定網卡）**：
  ```powershell
  python main.py --model GFND-1A3A --iface "乙太網路" --ip 192.168.3.12 --station-name gfnd-1a3a
  ```
* **執行自動化測試**：
  ```powershell
  python -m unittest discover -s tests -v
  ```

> **提示**：連接實體 `RJ71PN92` 時，請確認 Windows 防火牆已允許 UDP `34964` 埠通訊，且測試網卡與 `RJ71PN92` 處於同一網段。

---

## 資料來源

本專案之設備參數、識別碼與 I/O 資料配置皆依據以下官方公開文件與檔案：
* 放伴智能股份有限公司（Daudin Co., LTD.）產品型錄：`docs/datasheets/GFND-1A1A.pdf`、`docs/datasheets/GFND-1A3A.pdf`、`docs/datasheets/GFND-3A3A.pdf`
* 放伴智能股份有限公司官方 GSDML 檔案：`gsdml/GSDML-V2.33 / V2.35 / V2.43-Daudin-GFND-Series-20250515.zip`
* 軟體功能規格書：`docs/SOFTWARE_SPEC.md`

---

## AI 輔助開發與免責聲明

* **AI 協作聲明**：本專案之程式碼架構、PROFINET 協定核心實作、Web 控制介面與技術文件係透過 AI 輔助設計與生成，並經自動化測試驗證。
* **免責聲明**：本專案為**教學、研究與離線開發測試用途之軟體模擬器**，並非放伴智能股份有限公司（Daudin）或三菱電機（Mitsubishi Electric）官方發行或認證之韌體/工具。實際工控現場部署前，請務必使用原廠硬體進行完整驗證；作者與相關人員不對因使用本軟體所造成之任何設備損壞、產線停機或資料遺失負擔任何法律責任。

---

## 授權條款 (MIT License)

```text
MIT License

Copyright (c) 2026

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
