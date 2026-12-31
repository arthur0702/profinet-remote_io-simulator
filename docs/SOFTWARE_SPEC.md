# 軟體功能規格書：Daudin GFND 系列 PROFINET IO 模擬器

## 1. 模組目的與邊界

### 1.1 負責範圍
* **GSDML 設備規格解析**：從 Daudin GFND 系列 GSDML 檔案（`.zip` 或 `.xml`）載入 `VendorID`、`DeviceID`、DAP 模組識別碼及週期性 I/O 位元組長度。
* **虛擬 I/O 設備模擬**：模擬 `GFND-1A1A`（32 點 DI）、`GFND-1A3A`（16 點 DI / 16 點 DO）與 `GFND-3A3A`（32 點 DO）的數位輸入/輸出狀態、前端 LED 狀態（PWR、SYS、ALM、COM、Link1、Link2）、DO→DI 延遲閉迴路回授（Loopback）及 Watchdog 安全輸出（FSV）。
* **PROFINET IO 裝置端協定處理**：
  * Layer 2 DCP 探索與組態（Identify、Get、Set IP/Station Name/Signal/ResetToFactory）。
  * UDP 埠 `34964`（可自訂）DCE/RPC Context Manager（Connect、Read I&M0、Write、Control `ParameterEnd` 與回送 `ApplicationReady`、Release）。
  * `RT_CLASS_1`（EtherType `0x8892`）週期性 Input/Output 資料交換與通訊逾時 Watchdog 監控。
* **雙模式網路傳輸**：支援 Npcap/Scapy 實體網卡 Layer 2 收發（對接三菱 `RJ71PN92` 等實體控制器）與純 Python 記憶體 `VirtualL2Bus`（供本機測試）。
* **Web 監控與即時設定介面**：提供 HTTP REST API 與網頁控制面板，供使用者即時檢視 I/O、切換運作模式、注入 DI 訊號與調整網路/FSV/Loopback 參數。

### 1.2 不負責範圍
* 不支援 PROFINET `RT_CLASS_3`（IRT 等時同步）、`LLDP`/`SNMP` 實體封包回應或 MRPD 環網備援協定。
* 不支援實體硬體電氣特性模擬（如 24VDC 過電壓/低電壓保護、0.5A 負載電流限制或數位隔離器延遲）。
* 不負責作業系統本機網卡 IP 的實際修改（DCP Set IP 僅更新模擬器內部組態，不會變更 Windows 網卡設定）。
* Web GUI 的設定變更僅存於執行期記憶體，不會自動回寫至 `configs/devices.yaml`。

---

## 2. 外部介面與資料定義

### 2.1 CLI 與 YAML 啟動參數
| 參數名稱 | 方向 | 型別 | 有效範圍 / 格式 | 預設值 | 說明 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `--model` / `model` | 輸入 | String | `GFND-1A1A`, `GFND-1A3A`, `GFND-3A3A` | 無（必填其一） | 指定模擬設備型號 |
| `--station-name` / `station_name` | 輸入 | String | 小寫 DNS 相容字串 | 取自 GSDML | PROFINET 站台名稱 |
| `--ip` / `ip_address` | 輸入 | String | IPv4 位址格式 | `192.168.3.11` | 設備回報之 IP 位址 |
| `netmask` | 輸入 | String | IPv4 子網路遮罩 | `255.255.255.0` | 設備子網路遮罩 |
| `gateway` | 輸入 | String | IPv4 閘道位址 | `192.168.3.1` | 設備預設閘道 |
| `--mac` / `mac_address` | 輸入 | String | 6 組 Hex MAC | `02:00:d5:00:00:01` | 設備 Layer 2 MAC 位址 |
| `--iface` / `interface` | 輸入 | String | 網卡名稱或 `virtual` | `virtual` | 傳輸後端選擇 |
| `--rpc-port` / `rpc_port` | 輸入 | Integer | `0` ~ `65535` | `34964` | DCE/RPC UDP 監聽埠 |
| `--web-host` | 輸入 | String | IPv4 位址 | `127.0.0.1` | Web UI 綁定位址 |
| `--web-port` | 輸入 | Integer | `0` ~ `65535`（`0` 為停用） | `8080` | Web UI HTTP 埠 |

### 2.2 PROFINET 協定與 GSDML 識別資料
| 欄位名稱 | 方向 | 型別 | 數值 / 範圍 | 預設值 | 說明 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `VendorID` | 輸出 | UInt16 | `0x0760` | `0x0760` | Daudin 廠商代碼 |
| `DeviceID` | 輸出 | UInt16 | `0xD500` | `0xD500` | GFND 系列設備代碼 |
| `ModuleIdentNumber` | 輸出 | UInt32 | `0x0000D583` / `D581` / `D585` | 依型號而定 | 分別對應 1A1A / 1A3A / 3A3A |
| `Input Data` (Dev→Ctrl) | 輸出 | Bytes | 4B (1A1A) / 2B (1A3A) / 0B (3A3A) | 全 `0x00` | Little-Endian 位元遮罩（CH1-8 為 Byte 0） |
| `Output Data` (Ctrl→Dev) | 輸入 | Bytes | 0B (1A1A) / 2B (1A3A) / 4B (3A3A) | 全 `0x00` | Little-Endian 位元遮罩 |
| `IOPS` / `IOCS` | 雙向 | UInt8 | `0x80` (GOOD) 等 | `0x80` | PROFINET IO 資料品質狀態 |
| `DataStatus` | 雙向 | UInt8 | Bit 2 (`0x04`) 為 Valid | `0x35` | RT 訊框 APDU 狀態（Primary + Valid + RUN） |

### 2.3 Web REST API 介面
| 端點 | 方法 | 請求欄位與型別 | 回應格式 | 說明 |
| :--- | :--- | :--- | :--- | :--- |
| `/api/devices` | `GET` | 無 | `{"devices": [...]}` | 取得所有模擬設備即時狀態快照 |
| `/api/devices/{idx}/mode` | `POST` | `mode`: `"normal" \| "init" \| "error"` | `{"ok": true}` | 切換設備運作模式 |
| `/api/devices/{idx}/watchdog` | `POST` | `{}` | `{"ok": true}` | 手動觸發 Watchdog 逾時與 FSV |
| `/api/devices/{idx}/di` | `POST` | `channel`: int, `state`: bool | `{"ok": true}` | 設定單一 DI 通道狀態 |
| `/api/devices/{idx}/di_mask` | `POST` | `mask`: int 或 Hex 字串 | `{"ok": true}` | 批次寫入 DI 位元遮罩 |
| `/api/devices/{idx}/network` | `POST` | `station_name`, `ip_address`, `netmask`, `gateway` | `{"ok": true}` | 修改站台名稱與網路組態 |
| `/api/devices/{idx}/fsv` | `POST` | `enabled`: bool, `mask`: int/Hex | `{"ok": true}` | 設定 Watchdog FSV 啟用與安全值 |
| `/api/devices/{idx}/loopback` | `POST` | `do_ch`: int, `di_ch`: int, `delay_sec`: float, `invert`: bool | `{"ok": true}` | 新增 DO→DI 延遲回授規則 |
| `/api/devices/{idx}/loopback_clear` | `POST` | `{}` | `{"ok": true}` | 清除所有 Loopback 規則 |

---

## 3. 核心處理規則

1. **DCP 探索與組態規則**：
   * 僅處理目的 MAC 為群播/廣播或本機 MAC 且 EtherType 為 `0x8892`（支援 802.1Q VLAN 標籤）的 `Request` 訊框。
   * `Identify` 請求在符合 `All`、`NameOfStation`、`DeviceID`（Vendor+Device）或 `VendorValue` 其一條件時，回傳包含選項清單、廠商名稱、站台名稱、DeviceID、IO-Device 角色及 IP 參數的 `0xFEFF` 回應。
   * `Set Signal` 指令會將設備閃燈計時器設為「目前單調時間 + 3.0 秒」，期間 `SYS` 閃爍綠燈、`ALM` 恆亮綠燈、`COM` 閃爍綠燈。
2. **DCE/RPC AR 建立與生命週期**：
   * 收到 `Connect (opnum=0)` 時，解析控制器 MAC、Object UUID、UDP 回呼埠及 Input/Output CR 參數；若控制器指定之 `FrameID` 落在 `0x8000`~`0xFBFF` 則沿用，否則由設備端自 `0x8001` 起依序配發。
   * 收到 `Read (opnum=2)` 且 Index 為 `0xAFF0` 時，回傳包含 `VendorID`、型號與序號的 I&M0 區塊；其他 Index 回傳空資料。
   * 收到 `Control ParameterEnd (opnum=4)` 後，啟動週期性 RT 傳送任務，並於 20ms 後主動發送 `ApplicationReady` RPC 請求至控制器回呼埠。
   * 收到 `Release (opnum=1)` 後，停止週期性 RT 傳送並清除作用中 AR。
3. **RT_CLASS_1 週期性資料交換與計時規則**：
   * 傳送週期計算公式：`cycle_sec = max(0.002, send_clock_factor * reduction_ratio * 0.00003125)`（秒），C_SDU 最小長度為 `40` Bytes。
   * 每個週期依序推進 `Loopback` 延遲計時器、檢查 Watchdog、組裝 Input 資料與 `IOPS=0x80`，並將 `CycleCounter` 遞增 `(send_clock_factor * reduction_ratio) & 0xFFFF`。
   * 僅當接收到的 Output RT 訊框 `FrameID` 符合且 `DataStatus` Valid 位元 (`0x04`) 為 1 時，更新 `DO` 狀態並重設最後接收時間。
4. **LED 狀態優先序**：
   * `ERROR` 模式 > `DCP Signal` 閃燈期間 > `INIT` 模式 > `NORMAL` 模式（`NORMAL` 下若 `watchdog_tripped` 為真則 `ALM` 閃紅燈且 `COM` 亮紅燈）。

---

## 4. 異常處理與錯誤碼

| 觸發條件 | 系統保護動作 | 錯誤碼 / 回應 | 恢復方式 |
| :--- | :--- | :--- | :--- |
| RT Output 超過 `wd_sec` 未收到有效訊框（`wd_sec = max(0.1, cycle_sec * max(3, watchdog_factor))`） | 觸發 `on_watchdog_timeout()`：`com_active` 設為 `False`、`watchdog_tripped` 設為 `True`；若 `fsv_enabled` 為真，將 DO 重設為 `fsv_values` | 無協定錯誤碼（LED 顯示 `ALM` 紅閃、`COM` 紅燈） | 控制器重新建立 AR 或再次送出有效 RT Output 訊框 |
| DCP `Set` 收到不支援的 Option/Suboption | 略過該區塊不修改設備狀態 | DCP Response Block 錯誤碼 `0x01` | 控制器改送支援的 Option |
| DCE/RPC 收到未支援的 `opnum` | 記錄 Warning 日誌並忽略該封包 | 不回傳 RPC 回應 `[待人工確認]` | 控制器僅使用標準 `0~4` opnum |
| Web API 請求格式錯誤、索引越界或未知 `action` | 不異動設備狀態 | HTTP `400 Bad Request` 或 `404 Not Found` 搭配 JSON `{"error": ...}` | 修正請求路徑或 JSON 內容後重送 |
| `create_device` 傳入不支援型號或找不到 GSDML | 中斷設備建立 | 拋出 `ValueError` 或 `FileNotFoundError` | 確認型號名稱與 GSDML 檔案路徑 |

---

## 5. 待確認清單

1. `[待人工確認]` `RPCCMServer` 在 `Connect` 階段目前未拒絕不匹配的 `ExpectedSubmoduleBlockReq`（未產生 `ModuleDiffBlock 0x8104`），若實體三菱 `RJ71PN92` 組態了與 GSDML 不符的插槽或子模組，是否需回傳模組差異區塊仍待實機測試確認。
2. `[待人工確認]` `RPCCMServer` 收到未支援的 `opnum` 時目前不回傳 DCE/RPC Reject/Fault 封包，需確認 `RJ71PN92` 在異常情況下是否會因等待逾時而卡住連線重試。
3. `[待人工確認]` `ProfinetDeviceAdapter` 在多台虛擬設備同時使用 `VirtualL2Bus` 時，若未在 `configs/devices.yaml` 指定不同的 `rpc_port`（如預設皆為 `34964`），同一台主機上綁定相同 IP/Port 會發生衝突；實體多機測試時的本機多 IP 綁定策略需依實際測試環境確認。
4. `[待人工確認]` `BaseGFNDDevice.get_led_state(now=0.0)` 在 Web API `snapshot()` 呼叫時未傳入 `time.monotonic()`，導致 `DCP Signal` 3 秒閃燈效果目前不會反映在 Web UI 上。
