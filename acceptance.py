"""驗收清單 (acceptance checklist): default items + log evidence counter.

Each component (tsc / acsbridge) has an item template seeded from
SEED_SETS. Every set has its own flag in `settings`, so deleting an item
from the UI doesn't bring it back, and a set added later still reaches a
database that was seeded before it existed.

log_key format:
    acsbridge  CMD_ID (e.g. R007) or S020:<CEID> (e.g. S020:1008); events
               acsbridge sends with CEID 0 (no code in its CEID table) add
               their CEID_DESC_EN: S020:0:TSCPauseInitiated (shown as S020:0);
               RESULT_KEYED commands add the reply's Result: A016:PASS
    tsc        S6F11 event name in tsc.log (e.g. TransferCompleted);
               trailing * = prefix match (AlarmSet* covers AlarmSet10008);
               alarms add their SubCode: AlarmSet10007:TSC029; other
               events of a recovery command (CommandID R<id>) add :R:
               TransferCompleted:R;
               AMR packets in Gyro_<vehicle>_raw.log as direction +
               packet (RAW_KEYED heads only): TSC<=P891 / TSC=>P890;
               action_logger.log print_actions plans touching an oven
               twice or more, judged against OVEN_ORDER: OvenOrder:OK /
               OvenOrder:NG
Items without log_key are manual-only checks.
"""
import gzip
import io
import json
import os
import re
import tokenize
from collections import Counter
from datetime import datetime

from bridge_parser import _parse_ts, _safe_eval, parse_bridge_line


COMPONENTS = ("tsc", "acsbridge")
SAMPLES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "acceptance_samples.json")

_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
_TSC_S6F11_RE = re.compile(r"secsgem_gemHandler_callback_S6F11\]:([A-Za-z]+\d*):")
_TSC_SUBCODE_RE = re.compile(r"'SubCode': '([^']+)'")
# Gyro_<vehicle>_raw.log: "<ts>,mmm [DEBUG]: TSC <= 4, P891, 3873"
# (direction, size, packet, systemId; the reply / ack reuses the systemId).
# Timestamp optional so a pasted Spec-style line still counts.
_RAW_RE = re.compile(r"^(?:\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d+ )?\[\w+\]: TSC (<=|=>) \d+, (\S+), (\d+)")
_RAW_NAME_RE = re.compile(r"^Gyro_(\w+?)_raw\.log")
# Raw packets counted as TSC<=<head><flag>: P89 = robot check for EQ
# (AMR P891 asks, TSC answers P891 allow / P890 reject).
RAW_KEYED = ("P89",)
# TSC's recovery command after a failed transfer: "R" + the original
# CommandID (vehicle.py do_fault_recovery), e.g. to the NGPORT after Load NG.
_TSC_RCMD_RE = re.compile(r"'Command(?:ID|Info)': \[?'R\d")
# action_logger.log print_actions plan, per vehicle thread:
#   "<ts>--[new_algorithm.py]--[print_actions]--[line:686]--[INFO]--[MG503]--cost: 10403"
#   "...--[MG503]--   1. DEPOSIT cargo1=GY001       port=E0175458_L1L    point=...  BUF01"
#   "...--[MG503]--   2. SHIFT   cargo=GY002        port=E0175458_L2L    point=...  -> E0175458_L1R"
# then a closing "====" line.
_PLAN_RE = re.compile(r"--\[print_actions\]--\[line:\d+\]--\[\w+\]--\[([^\]]*)\]--(.*)$")
_PLAN_ACT_RE = re.compile(r"^\s*(\d+)\.\s+(ACQUIRE|DEPOSIT|SHIFT)\s+cargo\d?=\S*\s+port=(\S+)\s+point=\S+(?:\s+->\s*(\S+))?")


def _eq_ports(eq, names):
    return ["%s_%s" % (eq, n) for n in names]


# Oven port order from tsc apply_constraints() (algorithm/schedule_algorithm/
# new_algorithm_M1.py; new_algorithm.py for K11, whose k11_oven_eq marks
# E0135551 / E0138114 as 2500 ovens). Earlier = inner: every outer port must
# be empty to reach a port, so a plan deposits in list order and acquires in
# reverse. Keep in sync when TSC changes the rules.
_OVEN_LR = ("L1L", "L1R", "L2L", "L2R", "L3L", "L3R")
_OVEN_O12 = ["O%d" % i for i in range(1, 13)]
_OVEN_2500_K11 = (["L1I%d" % i for i in range(1, 5)] + ["L1O%d" % i for i in range(1, 6)]
                  + ["L2O%d" % i for i in range(1, 6)])
OVEN_ORDER = {
    "Oven_2630_Up": _eq_ports("E0175458", _OVEN_LR),
    "Oven_2630_Down": _eq_ports("E0176186", _OVEN_LR),
    "Oven_2500_Down": _eq_ports("E0174341", _OVEN_O12),
    "Oven_2500_UP": _eq_ports("E0174139", ["I%d" % i for i in range(1, 6)] + _OVEN_O12),
    "E0135551": _eq_ports("E0135551", _OVEN_2500_K11),
    "E0138114": _eq_ports("E0138114", _OVEN_2500_K11),
}
_OVEN_RANK = {name: {p: i for i, p in enumerate(ports)} for name, ports in OVEN_ORDER.items()}
# Commands whose MES reply Result is checked value by value (A016 door:
# OK / PASS / NG) — counted as <CMD_ID>:<Result>.
RESULT_KEYED = ("A016",)
# acsbridge forwarding a MES command to TSC (R007 / S001 / A009 ...): same
# TID as the request, so it belongs in the evidence but isn't counted.
_TSC_FWD_RE = re.compile(r"tsc\s*(?:<<|>>)[a-z]*\s*\w+\s*:(\{.+\})\s*$")


# Chinese name shown after the event name in titles. TSC names Load / UnLoad
# from the equipment's side: TrUnLoadReq / EqUnloadComplete happen at the
# source port (取貨), TrLoadReq / EqLoadComplete at the destination (放貨).
EVENT_ZH = {
    "TransferInitiated": "搬送開始",
    "VehicleAssigned": "派車",
    "VehicleDeparted": "車輛離站",
    "VehicleArrived": "車輛到站",
    "TrUnLoadReq": "取貨請求",
    "VehicleAcquireStarted": "開始取貨",
    "VehicleAcquireCompleted": "取貨完成",
    "EqUnloadComplete": "取貨交握完成",
    "CarrierInstalled": "貨物上車",
    "Transferring": "搬送中",
    "TrLoadReq": "放貨請求",
    "TrBackReq": "EQ 確認請求",
    "VehicleDepositStarted": "開始放貨",
    "VehicleDepositCompleted": "放貨完成",
    "EqLoadComplete": "放貨交握完成",
    "CarrierRemoved": "貨物下車",
    "TransferCompleted": "搬送完成",
    "VehicleUnassigned": "解除派車",
    "VehicleShiftStarted": "移載開始",
    "VehicleShiftCompleted": "移載完成",
    "TransferAbortInitiated": "刪除開始",
    "TransferAbortCompleted": "刪除完成",
    "TransferAbortFailed": "刪除失敗",
    "TransferCancelInitiated": "取消開始",
    "TransferCancelCompleted": "取消完成",
    "TransferCancelFailed": "取消失敗",
    "VehicleInstalled": "車輛上線",
    "VehicleRemoved": "車輛下線",
    "VehicleChargeStarted": "開始充電",
    "VehicleChargeCompleted": "充電完成",
    "OpenDoorAcquire": "請求開門",
    "TSCPauseInitiated": "暫停開始",
    "TSCPauseCompleted": "暫停完成",
    "TSCAutoCompleted": "恢復自動",
    "AlarmSet": "告警發生",
    "AlarmClear": "告警解除",
}


def _ev(name):
    return "%s %s" % (name, EVENT_ZH[name])


def _tsc(category, name, expected, log_key=None):
    return (category, log_key or name, _ev(name), expected)


def _s020(category, ceid, name):
    if ceid == 0:
        return (category, "S020:0:%s" % name, "%s (CEID 0)" % _ev(name),
                "上報 MES CEID 0 / CEID_DESC_EN %s, AGV_ID / REPORTLIST 欄位正確" % name)
    return (category, "S020:%s" % ceid, "%s (CEID %s)" % (_ev(name), ceid),
            "上報 MES CEID %s, AGV_ID / REPORTLIST 欄位正確" % ceid)


# (category, log_key, title, expected) — order here becomes sort_order.
DEFAULT_ITEMS = {
    "tsc": [
        ("基本", None, "服務啟動 / 版本確認", "tsc 服務啟動無錯誤, version.txt 與本次發布版本一致"),
        ("基本", None, "UI 登入與地圖顯示", "UI 可登入, 地圖 / 車輛 / 站點狀態顯示正常"),
        ("基本", None, "SECS/GEM 連線", "與 Host 建立連線, 事件可正常上報"),
        _tsc("搬送流程", "TransferInitiated", "收到派令後上報, CommandID 正確"),
        _tsc("搬送流程", "VehicleAssigned", "派車後上報, CommandIDList 含本次 CommandID"),
        _tsc("搬送流程", "VehicleDeparted", "車輛離站上報, VehicleID 正確"),
        _tsc("搬送流程", "VehicleArrived", "車輛到站上報, VehicleID 正確"),
        _tsc("搬送流程", "TrUnLoadReq", "到達來源 port 請求取貨"),
        _tsc("搬送流程", "VehicleAcquireStarted", "開始取貨, PortID = 來源 port"),
        _tsc("搬送流程", "VehicleAcquireCompleted", "取貨完成, PortID = 來源 port"),
        _tsc("搬送流程", "EqUnloadComplete", "來源 port 交握完成"),
        _tsc("搬送流程", "CarrierInstalled", "Carrier 上車, CarrierID 正確"),
        _tsc("搬送流程", "Transferring", "搬送中狀態上報"),
        _tsc("搬送流程", "TrLoadReq", "到達目的 port 請求放貨"),
        _tsc("搬送流程", "VehicleDepositStarted", "開始放貨, PortID = 目的 port"),
        _tsc("搬送流程", "VehicleDepositCompleted", "放貨完成, PortID = 目的 port"),
        _tsc("搬送流程", "EqLoadComplete", "目的 port 交握完成"),
        _tsc("搬送流程", "CarrierRemoved", "Carrier 下車, CarrierID 正確"),
        _tsc("搬送流程", "TransferCompleted", "搬送完成, CommandInfo 帶本次 CommandID"),
        _tsc("搬送流程", "VehicleUnassigned", "任務結束解除派車"),
        _tsc("Abort / Cancel", "TransferAbortInitiated", "下達 Abort 後上報"),
        _tsc("Abort / Cancel", "TransferAbortCompleted", "Abort 完成, 命令從佇列移除"),
        _tsc("Abort / Cancel", "TransferCancelInitiated", "下達 Cancel 後上報"),
        _tsc("Abort / Cancel", "TransferCancelCompleted", "Cancel 完成, 命令從佇列移除"),
        _tsc("車輛 / 充電 / 門", "VehicleInstalled", "車輛上線上報"),
        _tsc("車輛 / 充電 / 門", "VehicleRemoved", "車輛下線上報"),
        _tsc("車輛 / 充電 / 門", "VehicleChargeStarted", "開始充電上報"),
        _tsc("車輛 / 充電 / 門", "VehicleChargeCompleted", "充電完成上報"),
        _tsc("車輛 / 充電 / 門", "OpenDoorAcquire", "過自動門前請求開門"),
        _tsc("系統狀態", "TSCPauseInitiated", "下達 Pause 後上報"),
        _tsc("系統狀態", "TSCPauseCompleted", "Pause 完成上報"),
        _tsc("系統狀態", "TSCAutoCompleted", "恢復 Auto 完成上報"),
        _tsc("告警", "AlarmSet", "觸發告警後上報 AlarmSet<ID>, Level / SubCode 正確", "AlarmSet*"),
        _tsc("告警", "AlarmClear", "告警排除後上報 AlarmClear<ID>, 與 AlarmSet 成對", "AlarmClear*"),
    ],
    "acsbridge": [
        ("基本", None, "服務啟動 / 版本確認", "acsbridge 服務啟動無錯誤, 版本與本次發布一致"),
        ("基本", "S001", "S001 PC_LINK 連線建立", "連線建立, PROGRAM_NAME / VERSION 正確"),
        ("基本", "S016", "S016 SYSTEM_TIMING 系統校時", "校時訊息 DATETIME 正確"),
        ("派令 / 指令", "R007", "R007 ROBOT_SOURCEPORT_TO_DESTPORT 搬送派令", "派令下達並回覆 Result 正常"),
        ("派令 / 指令", "A022", "A022 CHANGE_DEST_PORT 變更目的 port", "變更目的 port, NEWPORT 轉送 MCS"),
        ("派令 / 指令", "S017", "S017 SYSTEM_ABORT 取消命令", "取消命令轉送 MCS 執行 abort"),
        _s020("S020 搬送流程", 1009, "TransferInitiated"),
        _s020("S020 搬送流程", 1017, "VehicleAssigned"),
        _s020("S020 搬送流程", 1018, "VehicleDeparted"),
        _s020("S020 搬送流程", 1013, "VehicleArrived"),
        _s020("S020 搬送流程", 1015, "VehicleAcquireStarted"),
        _s020("S020 搬送流程", 1016, "VehicleAcquireCompleted"),
        _s020("S020 搬送流程", 1027, "CarrierInstalled"),
        _s020("S020 搬送流程", 1012, "Transferring"),
        _s020("S020 搬送流程", 1020, "VehicleDepositStarted"),
        _s020("S020 搬送流程", 1021, "VehicleDepositCompleted"),
        _s020("S020 搬送流程", 1028, "CarrierRemoved"),
        _s020("S020 搬送流程", 1008, "TransferCompleted"),
        _s020("S020 搬送流程", 1026, "VehicleUnassigned"),
        _s020("S020 搬送流程", 1041, "VehicleShiftStarted"),
        _s020("S020 搬送流程", 1040, "VehicleShiftCompleted"),
        _s020("S020 Abort / Cancel", 1004, "TransferAbortInitiated"),
        _s020("S020 Abort / Cancel", 1002, "TransferAbortCompleted"),
        _s020("S020 Abort / Cancel", 1003, "TransferAbortFailed"),
        _s020("S020 Abort / Cancel", 1007, "TransferCancelInitiated"),
        _s020("S020 Abort / Cancel", 1005, "TransferCancelCompleted"),
        _s020("S020 Abort / Cancel", 1006, "TransferCancelFailed"),
        _s020("S020 車輛 / 充電 / 門", 1024, "VehicleInstalled"),
        _s020("S020 車輛 / 充電 / 門", 1025, "VehicleRemoved"),
        _s020("S020 系統", 0, "TSCPauseInitiated"),
        _s020("S020 系統", 0, "TSCPauseCompleted"),
        ("AMR 狀態", "A008", "A008 PROCESS_CHANGE 狀態變化", "狀態變化上報, 電量 / 位置 / CURRENT_COMMAND 正確"),
        ("AMR 狀態", "A009", "A009 PROCESS_STATUS 狀態查詢", "狀態查詢訊息正常"),
        ("AMR 狀態", "A010", "A010 ALL_AMR_STATUS 全車狀態", "定期上報全車 AMR_INFO"),
        ("AMR 狀態", "A013", "A013 OUT_CHARGE_STATION 離開充電站", "離開充電站, 電池資訊完整"),
        ("AMR 狀態", "A014", "A014 BACK_TO_CHARGE_STATION 回充電站", "回充電站, 電池資訊完整"),
        ("動作 / 例外通知", "A015", "A015 ACTION_NOTICE 動作通知", "動作通知 TRANSID / DEST_LOC 正確處理"),
        ("動作 / 例外通知", "A016:OK", "A016 DOOR_PASS 過門 (Result OK)",
         "MES 回 OK, TSC 收到 OPENED / CLOSED; ACTION / CURR_LOC 正確"),
        ("動作 / 例外通知", "A016:PASS", "A016 DOOR_PASS 過門 (Result PASS)",
         "MES 回 PASS, TSC 收到 PASS; ACTION / CURR_LOC 正確"),
        ("動作 / 例外通知", "A016:NG", "A016 DOOR_PASS 過門 (Result NG)",
         "MES 回 NG, TSC 收到 NG; ACTION / CURR_LOC 正確"),
        ("動作 / 例外通知", "A017", "A017 EXCEPTION_NOTICE 例外通知", "例外通知 NGPORT / NEWPORT 正確處理"),
        ("動作 / 例外通知", "A023", "A023 GET_ROUTE_FAILED 取路徑失敗", "取路徑失敗有上報"),
        ("CLIP ID", "A020", "A020 CHECK_CLIPID 檢查 CLIP ID", "ORI_CLIP_ID 與 CLIP_ID 比對正確"),
        ("CLIP ID", "A021", "A021 UPDATE_CLIPID 更新 CLIP ID", "CLIP ID 更新轉送 MCS"),
        ("告警", "S007", "S007 ALARM 異常", "ALID / ALID_DESC 正確"),
        ("告警", "S008", "S008 Warning 警告", "ALID / ALID_DESC 正確"),
    ],
}

# TrBackReq: while depositing the AMR sends P891 (raw log), TSC reports
# TrBackReq and answers P891 / P890 once the Host replies (vehicle.py
# trbackreq_cmd). Interlock: BaseSource / Dest / ShiftInterlockWarning all
# raise ALID 10007 and differ only by SubCode.
_TRB = "TrBackReq / P89"
_IL = "Interlock"
TSC_TRBACK_INTERLOCK_ITEMS = [
    (_TRB, "TSC<=P891", "P891 AMR 請求 EQ 確認 (raw_log)",
     "放貨 (Depositing) 時 AMR 送 P891, TSC 回 S90 (同 systemId); 看 Gyro_<車>_raw.log"),
    _tsc(_TRB, "TrBackReq", "收到 P891 後上報 TrBackReq (CEID 903), VehicleID / TransferPort = 目的 port / CarrierID 正確"),
    (_TRB, "TSC=>P890", "P890 TSC 拒絕 (Host NG)", "Host 回 NG 時 TSC 送 P890 給 AMR, AMR 回 S90, 並上報 AlarmSet10016 (TSC028)"),
    (_TRB, "AlarmSet10016:TSC028", "AlarmSet10016 EQ 確認失敗 (SubCode TSC028)",
     "Host 回 NG 後上報, ALTX 'Eq port check fail,For back', PortID = 目的 port, CommandID 正確"),
    (_TRB, "AlarmSet10016:TSC003", "AlarmSet10016 EQ 確認逾時 (SubCode TSC003)",
     "Host 超過 TrBackReqTimeout (TSCSettings Safety) 未回覆時上報, PortID = 目的 port; "
     "TSC003 也用在其他 EQ 逾時, 需確認前面有 TrBackReq"),
    (_IL, "AlarmSet10007:TSC029", "AlarmSet10007 Interlock 來源 port (SubCode TSC029)",
     "取貨 (Acquiring) 時 interlock 異常, ALTX 'interlock error,In source port', PortID = 來源 port, CommandID 正確"),
    (_IL, "AlarmSet10007:TSC030", "AlarmSet10007 Interlock 目的 port (SubCode TSC030)",
     "放貨 (Depositing) 時 interlock 異常, ALTX 'interlock error,In dest port', PortID = 目的 port, CommandID 正確"),
    (_IL, "AlarmSet10007:TSC032", "AlarmSet10007 Interlock 移載 port (SubCode TSC032)",
     "移載 (Shift) 時 interlock 異常, ALTX 'interlock error,In shift port', PortID = 移載 port, CommandID 正確"),
]

# Port 防呆: MES answers A015 with PORT_LIST, acsbridge turns a Load onto a
# full slot / an UnLoad from an empty one into Assert NG (foolproof_port_
# prefixes), and TSC raises EqLoad / EqUnLoadCheckFailWarning. 烤箱排序: the
# batch planner's oven port order, checked on action_logger.log plans.
_FP = "Port 防呆"
_OV = "烤箱排序"
TSC_PORT_OVEN_ITEMS = [
    (_FP, "AlarmSet10016:TSC027", "AlarmSet10016 放貨 port 防呆 (SubCode TSC027)",
     "目的 slot 已有料 (MES PORT_LIST = 1) 時 Host 回 NG, TrLoadReq 被拒; ALTX 'Safety check, Eq port check fail,For load', "
     "PortID = 目的 port, AMR 不放貨, 同 CommandID TransferCompleted ResultCode 10016"),
    (_FP, "AlarmSet10016:TSC002", "AlarmSet10016 取貨 port 防呆 (SubCode TSC002)",
     "來源 slot 沒料 (MES PORT_LIST = 0) 時 Host 回 NG, TrUnLoadReq 被拒; ALTX 'Safety check, Eq port check fail,For unload', "
     "PortID = 來源 port, AMR 不取貨, 同 CommandID TransferCompleted ResultCode 10016"),
    (_FP, "TransferCompleted:R", "TransferCompleted 退料命令 R<CommandID>",
     "放貨被拒後 TSC 產生 R<原 CommandID> 命令, 把車上的貨送到 Host 回的 NGPORT (沒帶則 unload_fault_erack), "
     "TransferCompleteInfo 目的 = NG port, ResultCode 0; R 命令也用在其他退料, 需對照前面的 TSC027"),
    (_OV, "OvenOrder:OK", "烤箱 port 排序正確 (action_logger 排程)",
     "同一趟排程進同一台烤箱 ≥2 次時: 放貨由內而外 (L1L→L1R→…→L3R / I1→I5→O1→O12), 取貨由外而內, "
     "同 port 先取後放; 證據第一行 # 為 TSC_TOOL 依 tsc apply_constraints 的判定"),
    (_OV, "OvenOrder:NG", "烤箱 port 排序違反 (應為 0)",
     "應為 0; 有的話證據第一行寫出順序相反的兩步, 對照 action_logger.log 該趟排程"),
]

# Manual checks against acsbridge_K11/config.py (fetched over SSH and shown
# next to the run; values are compared by the tester, not automatically).
_CFG = "Config (config.py)"
ACSBRIDGE_CONFIG_ITEMS = [
    (_CFG, None, "VERSION / VERSION_PREFIX", "與本次發布版本一致"),
    (_CFG, None, "test_type", "現場為 1 (0 = 模擬測試)"),
    (_CFG, None, "project_rack", "對應本廠 (5:K11, 6:M1, 7:K5-4F, 8:K3-1F)"),
    (_CFG, None, "MES 連線", "mes_ip / mes_port / mes_web_service_name 指向本廠 MES, mes_web_service_time_out 正確"),
    (_CFG, None, "E82 / E88 連線", "e82_ip / e82_port / e88_ip / e88_port 正確"),
    (_CFG, None, "AGVC / Bridge API URL", "agvc_* / block_node_api / get_bridge_status_api 主機正確, get_project_file_api 為本廠專案檔"),
    (_CFG, None, "現場開關", "has_acsbridge_status / need_do_erack_api 依現場啟用"),
    (_CFG, None, "本廠車輛與 port 清單", "project_rack 區塊內 AGV_array / amr_serial_map / do_api_port 與現場一致"),
    (_CFG, None, "eRack API URL", "check_erack_port_api_dict / send_in_out_to_erack_dict 為現場 IP, 非 127.0.0.1 模擬"),
    (_CFG, None, "foolproof_port_prefixes", "防呆 port 前綴正確"),
    (_CFG, None, "OOD / ODO 設定", "amr_odo_test / amr_ood_update_interval 符合現場需求"),
]

# Config item title → config.py attributes pasted as its evidence when the
# file is fetched (trailing * = prefix, e.g. mes_*).
CONFIG_EVIDENCE = {
    "VERSION / VERSION_PREFIX": ("VERSION_PREFIX", "VERSION"),
    "test_type": ("test_type",),
    "project_rack": ("project_rack",),
    "MES 連線": ("mes_*",),
    "E82 / E88 連線": ("e82_*", "e88_*"),
    "AGVC / Bridge API URL": ("agvc_*", "block_node_api", "get_bridge_status_api", "get_project_file_api"),
    "現場開關": ("has_acsbridge_status", "need_do_erack_api"),
    "本廠車輛與 port 清單": ("AGV_array", "amr_serial_map", "do_api_port"),
    "eRack API URL": ("check_erack_port_api_dict", "send_in_out_to_erack_dict"),
    "foolproof_port_prefixes": ("foolproof_port_prefixes",),
    "OOD / ODO 設定": ("amr_odo_test", "amr_ood_update_interval"),
}

# component → [(flag suffix, items)], applied in order.
SEED_SETS = {
    "tsc": [("", DEFAULT_ITEMS["tsc"]), ("_trback_interlock", TSC_TRBACK_INTERLOCK_ITEMS),
            ("_port_oven", TSC_PORT_OVEN_ITEMS)],
    "acsbridge": [("", DEFAULT_ITEMS["acsbridge"]), ("_config", ACSBRIDGE_CONFIG_ITEMS)],
}


_RACK_RE = re.compile(r"^\s*self\.project_rack\s*=\s*(\d+)")
_RACK_IF_RE = re.compile(r"^(\s*)(?:if|elif)\s+self\.project_rack\s*==\s*(\d+)\s*:")
_ATTR_RE = re.compile(r"^(\s*)self\.(\w+)\s*=(?!=)")


def _statement_rows(content):
    """{first row: last row} of each logical line, so a dict spread over
    several lines is pasted whole."""
    rows, start = {}, None
    try:
        for tok in tokenize.generate_tokens(io.StringIO(content).readline):
            if tok.type in (tokenize.NL, tokenize.COMMENT, tokenize.INDENT, tokenize.DEDENT):
                continue
            if start is None:
                start = tok.start[0]
            if tok.type == tokenize.NEWLINE:
                rows[start] = tok.end[0]
                start = None
    except (tokenize.TokenError, SyntaxError):
        pass
    return rows


def config_evidence(content, filename, header):
    """{Config item title: text} — the config.py statements each item checks
    (CONFIG_EVIDENCE), as `<filename>:<row>  <code>` under `header`.
    Settings inside `if/elif self.project_rack == N` blocks come only from
    the block of the rack this file is set to."""
    lines = content.split("\n")
    ends = _statement_rows(content)
    rack = next((m.group(1) for m in map(_RACK_RE.match, lines) if m), None)
    blocks = []   # (first row, last row, rack, header row) — rows are 1-based
    for i, line in enumerate(lines):
        m = _RACK_IF_RE.match(line)
        if not m:
            continue
        indent, j = len(m.group(1)), i + 1
        while j < len(lines):
            body = lines[j].strip()
            if body and not body.startswith("#") and len(lines[j]) - len(lines[j].lstrip()) <= indent:
                break
            j += 1
        blocks.append((i + 2, j, m.group(2), i + 1))
    attrs = []    # (row, name, block header row or None)
    for i, line in enumerate(lines):
        m = _ATTR_RE.match(line)
        if not m:
            continue
        row = i + 1
        blk = next((b for b in blocks if b[0] <= row <= b[1]), None)
        if blk and blk[2] != rack:
            continue
        attrs.append((row, m.group(2), blk[3] if blk else None))

    def show(row):
        first = lines[row - 1]
        indent = len(first) - len(first.lstrip())
        out = []
        for r in range(row, ends.get(row, row) + 1):
            text = lines[r - 1].rstrip()
            text = text[indent:] if text[:indent].isspace() else text.strip()
            out.append("%s:%-4d %s" % (filename, r, text))
        return out

    result = {}
    for title, names in CONFIG_EVIDENCE.items():
        hit = [a for a in attrs if any(a[1] == n or (n.endswith("*") and a[1].startswith(n[:-1])) for n in names)]
        if not hit:
            continue
        out, shown_hdr = [header], set()
        for row, _name, hdr in hit:
            if hdr and hdr not in shown_hdr:
                shown_hdr.add(hdr)
                out.extend(show(hdr))
            out.extend(show(row))
        result[title] = "\n".join(out)
    return result


def load_samples():
    """{component: {log_key: Spec}} — real log lines (same TID / same CMD_ID
    grouped, timestamp stripped) shown beside the tester's pasted evidence."""
    if not os.path.isfile(SAMPLES_PATH):
        return {}
    with open(SAMPLES_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


_SPEC_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:,\d{3})?[-\s]*", re.M)


def strip_log_time(text):
    """A Spec is the message format, so drop each line's leading log
    timestamp (and the '--' / '-' separator after it)."""
    return _SPEC_TS_RE.sub("", text)


def _line_ts(line):
    m = _TS_RE.match(line)
    return datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S") if m else None


# Where a message names its transfer command: S020 REPORTLIST CMD_ID /
# CMD_ID_LIST / CMD_ID_INFO, A015 / R007 / S007 TRANSID, A008 CURRENT_COMMAND,
# TSC CommandID / CommandIDList / CommandInfo.
_CMD_ONE = ("CMD_ID", "TRANSID", "CommandID")
_CMD_LIST = ("CMD_ID_LIST", "CommandIDList", "CURRENT_COMMAND")
_CMD_FIRST = ("CMD_ID_INFO", "CommandInfo")


def _command_ids(obj, out=None):
    """Transfer command ids referenced anywhere in a MESSAGE / event dict."""
    out = set() if out is None else out
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in _CMD_ONE:
                vals = [v]
            elif k in _CMD_LIST and isinstance(v, list):
                vals = v
            elif k in _CMD_FIRST and isinstance(v, list):
                vals = v[:1]
            else:
                _command_ids(v, out)
                continue
            out.update(c for c in vals if isinstance(c, str) and c.strip() and c != "None")
    elif isinstance(obj, list):
        for v in obj:
            _command_ids(v, out)
    return out


class _Exchange(object):
    __slots__ = ("ts", "lines", "cmds", "vehicle", "tags")

    def __init__(self, ts, vehicle):
        self.ts, self.lines, self.cmds, self.vehicle = ts, [], set(), vehicle
        self.tags = set()   # reply Results, so A016:PASS picks a whole A016 exchange

    def rank(self):
        # More lines first (a request still waiting for its reply loses to a
        # complete exchange), then newest
        return len(self.lines), self.ts

    def last_ts(self):
        return max(ts for ts, _l in self.lines)

    def text(self):
        return "\n".join(line for _ts, line in sorted(self.lines, key=lambda x: x[0]))


class Evidence(object):
    """Collected while scanning: the last few exchanges per log key, an
    exchange being the lines that share a TID (and AGV — old acsbridge TIDs
    only had second resolution). TSC events are one line each. pick() turns
    them into each item's pasted evidence."""
    KEEP = 10   # R007's completion report comes minutes after the request

    def __init__(self):
        self._groups = {}   # key → {gid: _Exchange}

    @staticmethod
    def _same_second(gid, other):
        """MES may echo a TID cut to seconds (20261201134406 for
        20261201134406952): same AGV + same first 14 digits joins."""
        a, b = gid[0], other[0]
        return (gid[1] == other[1] and isinstance(a, str) and isinstance(b, str)
                and min(len(a), len(b)) >= 14 and (a.startswith(b) or b.startswith(a)))

    def add(self, key, gid, ts, line, cmds=(), vehicle=None, tags=()):
        groups = self._groups.setdefault(key, {})
        x = groups.get(gid)
        if x is None:
            x = next((v for k, v in groups.items() if self._same_second(gid, k)), None)
        if x is None:
            if len(groups) >= self.KEEP:
                oldest = min(groups, key=lambda k: groups[k].ts)
                if ts <= groups[oldest].ts:
                    return
                del groups[oldest]
            x = groups[gid] = _Exchange(ts, vehicle)
        x.lines.append((ts, line))
        x.cmds.update(cmds)
        x.tags.update(tags)

    def _cands(self, log_key):
        if log_key.endswith("*"):
            prefix = log_key[:-1]
            return [x for k, xs in self._groups.items() if k.startswith(prefix) for x in xs.values()]
        if log_key in self._groups:
            return list(self._groups[log_key].values())
        # A016:PASS → the A016 exchanges whose reply said PASS
        base, _sep, tag = log_key.rpartition(":")
        return [x for x in self._groups.get(base, {}).values() if tag in x.tags]

    def pick(self, log_keys):
        """(command, {log_key: raw log lines}) — every item's evidence from
        one transfer command (CMD_ID / TRANSID / CommandID): the command seen
        in the most items, newest on ties. Items whose messages never name a
        command (EqLoadComplete, OpenDoorAcquire, A016 …) take the exchange
        inside that command's time span on the same vehicle; anything else
        falls back to its own newest complete exchange."""
        cands = {k: self._cands(k) for k in log_keys}
        cover = {}   # command → [keys, last ts]
        for k, xs in cands.items():
            for x in xs:
                for c in x.cmds:
                    cv = cover.setdefault(c, [set(), x.ts])
                    cv[0].add(k)
                    cv[1] = max(cv[1], x.ts)
        command = max(cover, key=lambda c: (len(cover[c][0]), cover[c][1])) if cover else None
        span = vehicles = None
        if command:
            mine = [x for xs in cands.values() for x in xs if command in x.cmds]
            span = (min(x.ts for x in mine), max(x.last_ts() for x in mine))
            vehicles = {x.vehicle for x in mine}
        out = {}
        for k, xs in cands.items():
            pool = [x for x in xs if command in x.cmds] if command else []
            if not pool and span:
                pool = [x for x in xs if not x.cmds and span[0] <= x.ts <= span[1]
                        and (x.vehicle is None or x.vehicle in vehicles)]
            pool = pool or xs
            if pool:
                out[k] = max(pool, key=_Exchange.rank).text()
        return command, out


def _add_bridge_evidence(evidence, keys, tid, message, ts, line, tags=()):
    agv = message.get("AGV_ID") if isinstance(message, dict) else None
    gid = (tid, agv) if tid else (ts, line)
    cmds = _command_ids(message)
    for key in keys:
        evidence.add(key, gid, ts, line.rstrip("\r\n"), cmds, agv, tags)


def _add_forward_evidence(evidence, line):
    m = _TSC_FWD_RE.search(line)
    ts = m and _parse_ts(line)
    if not ts:
        return
    d = _safe_eval(m.group(1))
    if d is None:
        try:
            d = json.loads(m.group(1))
        except ValueError:
            return
    if isinstance(d, dict) and d.get("CMD_ID"):
        _add_bridge_evidence(evidence, [d["CMD_ID"]], d.get("TID"), d.get("MESSAGE"), ts, line)


def raw_log_vehicle(name):
    """Vehicle id of a Gyro_<vehicle>_raw.log* file name, else None."""
    m = _RAW_NAME_RE.match(name)
    return m.group(1) if m else None


def _scan_raw(line, counts, evidence, vehicle, pending):
    """One Gyro_<vehicle>_raw.log line: count RAW_KEYED packets (TSC<=P891)
    and add the S ack that reuses their systemId to the same evidence.
    `pending` maps systemId → (direction, key, gid) until that ack. Returns
    the line's timestamp, None if it isn't a raw packet line."""
    r = _RAW_RE.match(line)
    if not r:
        return None
    ts = _line_ts(line)
    direction, packet, sysid = r.groups()
    if packet[:3] in RAW_KEYED:
        key = "TSC%s%s" % (direction, packet[:4])
        counts[key] += 1
        hit = pending[sysid] = (direction, key, (ts, vehicle, sysid))
    elif packet.startswith("S") and pending.get(sysid, ("",))[0] not in ("", direction):
        hit = pending.pop(sysid)
    else:
        return ts
    if evidence is not None and ts:
        evidence.add(hit[1], hit[2], ts, line.rstrip("\r\n"), (), vehicle)
    return ts


def _oven_violation(acts, rank):
    """'' when the (step, op, port) accesses to one oven keep its order —
    nothing touches an inner port after an outer deposit or before an outer
    acquire, and a port is emptied before it's refilled — else the first
    pair that doesn't."""
    for i, (s1, op1, p1) in enumerate(acts):
        for s2, op2, p2 in acts[i + 1:]:
            if rank[p1] > rank[p2] and op1 == "DEPOSIT":
                return "%s. DEPOSIT %s (外側) 在 %s. %s %s (內側) 之前" % (s1, p1, s2, op2, p2)
            if rank[p1] < rank[p2] and op2 == "ACQUIRE":
                return "%s. %s %s (內側) 在 %s. ACQUIRE %s (外側) 之前" % (s1, op1, p1, s2, p2)
            if p1 == p2 and op1 == "DEPOSIT" and op2 == "ACQUIRE":
                return "%s. DEPOSIT %s 在 %s. ACQUIRE 同 port 之前" % (s1, p1, s2)
    return ""


def _judge_plan(lines, acts, vehicle, counts, evidence):
    """Count OvenOrder:OK / NG once per oven the plan accesses twice or more;
    its evidence is the plan headed by a '#' line with the verdict."""
    ts = _line_ts(lines[0])
    for name, rank in _OVEN_RANK.items():
        mine = [a for a in acts if a[2] in rank]
        if len(mine) < 2:
            continue
        bad = _oven_violation(mine, rank)
        key = "OvenOrder:NG" if bad else "OvenOrder:OK"
        counts[key] += 1
        if evidence is not None and ts:
            verdict = bad or " → ".join("%s %s" % (op, port) for _s, op, port in mine)
            head = "# 烤箱排序 %s %s: %s" % (name, "NG" if bad else "OK", verdict)
            evidence.add(key, (ts, vehicle, name), ts, "\n".join([head] + lines), (), vehicle)


def _scan_plan(line, counts, evidence, plans):
    """One action_logger.log line: collect each vehicle's print_actions plan
    ("cost: N", numbered actions, closing ====) in `plans` and judge it when
    it closes. Returns the line's timestamp, None if it isn't a plan line."""
    p = _PLAN_RE.search(line)
    if not p:
        return None
    vehicle, body = p.groups()
    if body.startswith("cost:"):
        plans[vehicle] = ([line.rstrip("\r\n")], [])
    elif vehicle in plans:
        lines, acts = plans[vehicle]
        a = _PLAN_ACT_RE.match(body)
        if a:
            lines.append(line.rstrip("\r\n"))
            step, op, port, to = a.groups()
            if op == "SHIFT":
                acts.extend([(step, "ACQUIRE", port), (step, "DEPOSIT", to)])
            else:
                acts.append((step, op, port))
        elif body.startswith("="):
            del plans[vehicle]
            lines.append(line.rstrip("\r\n"))
            _judge_plan(lines, acts, vehicle, counts, evidence)
    return _line_ts(line)


def _scan(component, lines, counts, span, evidence=None, vehicle=None):
    """Add log_key occurrences in `lines` to counts; widen span [min, max];
    feed `evidence` (an Evidence) when given. `vehicle` names the AMR of a
    Gyro_<vehicle>_raw.log, whose lines don't carry it."""
    pending, plans = {}, {}
    for line in lines:
        if component == "acsbridge":
            ev = parse_bridge_line(line)
            if not ev:
                if evidence is not None:
                    _add_forward_evidence(evidence, line)
                continue
            if not ev["cmd_id"]:
                continue
            ts = ev["ts"]
            keys = [ev["cmd_id"]]
            # CEID shows up as int in some logs and str in others
            msg = ev["message"] or {}
            ceid = msg.get("CEID")
            if ev["cmd_id"] == "S020" and ceid is not None:
                keys.append("S020:%s" % ceid)
                # CEID 0 is shared by every event acsbridge has no code for
                if str(ceid) == "0" and msg.get("CEID_DESC_EN"):
                    keys.append("S020:0:%s" % msg["CEID_DESC_EN"])
            tags = ()
            if ev["cmd_id"] in RESULT_KEYED and ev["result"]:
                tags = (str(ev["result"]),)
                counts["%s:%s" % (ev["cmd_id"], tags[0])] += 1
            for key in keys:
                counts[key] += 1
            if evidence is not None:
                _add_bridge_evidence(evidence, keys, ev["tid"], ev["raw_message"], ts, line, tags)
        else:
            m = _TSC_S6F11_RE.search(line)
            if not m:
                ts = _scan_raw(line, counts, evidence, vehicle, pending)
                if ts is None:
                    ts = _scan_plan(line, counts, evidence, plans)
                if not ts:
                    continue
            else:
                ts = _line_ts(line)
                name = m.group(1)
                counts[name] += 1
                # AlarmSet10007:TSC029 — interlock source / dest / shift
                # share ALID 10007 and differ only by SubCode
                if name.startswith("Alarm"):
                    sub = _TSC_SUBCODE_RE.search(line, m.end())
                    tags = (sub.group(1),) if sub else ()
                else:
                    tags = ("R",) if _TSC_RCMD_RE.search(line, m.end()) else ()
                if tags:
                    counts["%s:%s" % (name, tags[0])] += 1
                if evidence is not None and ts:
                    d = _safe_eval(line[m.end():].strip())
                    d = d if isinstance(d, dict) else {}
                    # Also kept under its tagged key: Evidence keeps only the
                    # newest few per key, so a rare SubCode / R command would
                    # otherwise drop out behind the event's other occurrences
                    for key in [name] + ["%s:%s" % (name, t) for t in tags]:
                        evidence.add(key, (ts, line), ts, line.rstrip("\r\n"),
                                     _command_ids(d), d.get("VehicleID"), tags)
        if ts:
            if span[0] is None or ts < span[0]:
                span[0] = ts
            if span[1] is None or ts > span[1]:
                span[1] = ts


def count_log_keys(component, paths, evidence=None):
    """Count log_key occurrences across log files (both directions for
    acsbridge). Returns (Counter{key: n}, min_ts, max_ts)."""
    counts, span = Counter(), [None, None]
    for path in paths:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            _scan(component, f, counts, span, evidence, raw_log_vehicle(os.path.basename(path)))
    return counts, span[0], span[1]


def count_streams(component, streams, evidence=None):
    """count_log_keys for binary streams (SFTP files, uploads) given as
    (name, fileobj) pairs; .gz names are decompressed. Each stream is read
    before the next is pulled, so a generator can open them one at a time."""
    counts, span = Counter(), [None, None]
    for name, f in streams:
        if name.endswith(".gz"):
            f = gzip.GzipFile(fileobj=f)
        _scan(component, (raw.decode("utf-8", "replace") for raw in _iter_lines(f)), counts, span, evidence,
              raw_log_vehicle(name))
    return counts, span[0], span[1]


def _iter_lines(f, chunk=1 << 20):
    """Split a binary stream into lines in 1 MB reads — much faster than
    line-by-line readline() on an SFTP file."""
    tail = b""
    while True:
        buf = f.read(chunk)
        if not buf:
            break
        lines = (tail + buf).split(b"\n")
        tail = lines.pop()
        for line in lines:
            yield line
    if tail:
        yield tail


def log_name_match(component, name, dates, today):
    """Is `name` the component's log for one of `dates` (YYYY-MM-DD)?
    The live file (tsc.log) is today's; rotated ones carry their date
    (tsc.log.2026-11-30, .slice / .gz suffixes allowed)."""
    return _dated_name_match(component + ".log", name, dates, today)


def raw_log_name_match(name, dates, today):
    """log_name_match for Gyro_<vehicle>_raw.log* (tsc's AMR packet logs)."""
    vehicle = raw_log_vehicle(name)
    return bool(vehicle) and _dated_name_match("Gyro_%s_raw.log" % vehicle, name, dates, today)


def action_log_name_match(name, dates, today):
    """log_name_match for action_logger.log* (tsc's batch plans)."""
    return _dated_name_match("action_logger.log", name, dates, today)


def _dated_name_match(base, name, dates, today):
    if name == base:
        return today in dates
    return name.startswith(base + ".") and name[len(base) + 1:len(base) + 11] in dates


def count_text(component, text):
    """count_log_keys for log lines pasted as evidence."""
    counts, span = Counter(), [None, None]
    _scan(component, text.splitlines(), counts, span)
    return counts, span[0], span[1]


def match_count(counts, log_key):
    if log_key.endswith("*"):
        # One level only: AlarmSet* counts AlarmSet10007 but not its
        # AlarmSet10007:TSC029 again
        prefix = log_key[:-1]
        return sum(n for k, n in counts.items() if k.startswith(prefix) and ":" not in k[len(prefix):])
    return counts.get(log_key, 0)
