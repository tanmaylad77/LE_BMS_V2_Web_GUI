from __future__ import annotations

from dataclasses import dataclass
from .protection import LEGACY_KEYS, LEGACY_TEMP_KEYS


LEGACY_PACK_AH = 2000
EXTENDED_PACK_AH = 10000
CAPACITY_CAP = "pack_capacity_10000"


@dataclass(frozen=True)
class FirmwareProfile:
    name: str
    baudrate: int
    cell_count: int
    shunt_count: int
    telemetry_keys: tuple[str, ...]
    allowed_commands: tuple[str, ...]
    victron_temperature_default_c: int | None = None
    experimental: bool = False
    legacy_counting: bool = False
    protection_profile: str | None = None
    hard_cutoffs_supported: bool = False
    operation_supported: bool = False
    operate_readiness: bool = False
    operate_hold_reason: bool = False
    can2_auto_recover: bool = False
    can2_diagnostics_supported: bool = False
    can2_last_failure: bool = False
    soc_ramp: bool = False
    precise_capacity: bool = False
    direction_supported: bool = False
    pack_config_supported: bool = False
    source_status_supported: bool = False
    capture_supported: bool = True
    rtc_supported: bool = True
    temperature_source: str = "b_nodes"
    current_source: str = "cumulative_nodes"

    @property
    def geometry_reads(self) -> tuple[str, ...]:
        if self.precise_capacity:
            return ("PC10",)
        return ("PCFG",) if self.pack_config_supported else ()

    @property
    def reconcile_keys(self) -> tuple[str, ...]:
        return (*(("BCAP", "BORD") if self.capture_supported else ()), "CA10" if self.precise_capacity else "CAPA", "PSOC", "RCAP", *(("RTCS",) if self.rtc_supported else ()), *(("SOUR",) if self.source_status_supported else ()), *(("SDIR",) if self.direction_supported else ()), *self.geometry_reads, *self.operation_reads, *(("PRMS",) if self.protection_profile else ()))

    @property
    def operation_reads(self) -> tuple[str, ...]:
        return (*(("OPER",) if self.operation_supported else ()), *(("C2DG",) if self.can2_diagnostics_supported else ()))

    @property
    def poll_keys(self) -> tuple[str, ...]:
        return (
            *(("BCAP", "BORD", "BDBG") if self.capture_supported else ()),
            *self.operation_reads,
            *(("PRMS",) if self.protection_profile else ()),
            *self.geometry_reads,
            *(("SDIR",) if self.direction_supported else ()),
        )

    @property
    def legacy_parameter_reads(self) -> tuple[str, ...]:
        if self.protection_profile:
            return ()
        return LEGACY_KEYS + (LEGACY_TEMP_KEYS if self.temperature_source == "b_nodes" else ())

    def supports_command(self, command: str) -> bool:
        key = command[4:].split("=", 1)[0]
        if key in {"BCAP", "BORD", "BDBG", "BCLR"} and not self.capture_supported:
            return False
        if key in self.legacy_parameter_reads:
            return command == "GET+" + key
        if key == "HPRM":
            return bool(self.hard_cutoffs_supported and self.protection_profile and command.startswith("SET+HPRM=" + self.protection_profile + ":"))
        if key == "PRMS":
            return bool(self.protection_profile and (command == "GET+PRMS" or command.startswith("SET+PRMS=" + self.protection_profile + ":")))
        if key == "OPER":
            return self.operation_supported and command in {"GET+OPER", "SET+OPER=0", "SET+OPER=1"}
        if key == "C2FL":
            return self.can2_last_failure and command == "GET+C2FL"
        if key == "C2DG":
            return self.can2_diagnostics_supported and command == "GET+C2DG"
        if key == "SDIR":
            return self.direction_supported
        if key in {"PC10", "CA10"}:
            return self.precise_capacity and (key == "PC10" or command == "GET+CA10")
        if key == "PCFG":
            return self.pack_config_supported
        if key == "SOUR":
            return self.source_status_supported and command == "GET+SOUR"
        if key in {"RTCT", "RTCS"} and not self.rtc_supported:
            return False
        return key in {"RTCT", "RTCS"} and self.rtc_supported and command.startswith("GET+") or command in self.allowed_commands or key in {"CAPA", "PSOC"} and command.startswith("SET+") or key == "RTCT" and self.rtc_supported and command.startswith("SET+")

    def matches_source(self, source) -> bool:
        raw = self.current_source == "legacy_raw_host"
        expected = {"profile":"v1" if raw else "v2", "voltage":"bq76972" if raw else "b_nodes",
                    "current":"legacy_raw" if raw else "cumulative", "temperature":self.temperature_source,
                    "rtc":"ds3231" if self.rtc_supported else "unsupported"}
        if not isinstance(source, dict) or (self.operate_readiness and type(source.get("oready")) is not bool):
            return False
        if self.operate_hold_reason and "ohold" not in source:
            return False
        if self.can2_auto_recover and source.get("orecovery") not in {"idle", "pending"}:
            return False
        return all(source.get(key) == value for key,value in expected.items()) and source.get("soc") in ({"untrusted","runtime_estimate"} if raw else {"untrusted","cumulative"})

    def features(self) -> dict[str, object]:
        return {"victron_temperature_default_c": self.victron_temperature_default_c, "experimental": self.experimental, "capture": self.capture_supported, "rtc": self.rtc_supported,
                "temperature_source": self.temperature_source, "current_source": self.current_source,
                "protection": self.protection_profile, "legacy_parameter_reads": self.legacy_parameter_reads, "operation": self.operation_supported, "can2_auto_recover": self.can2_auto_recover, "can2_diagnostics": self.can2_diagnostics_supported,
                "reconcile_keys": list(self.reconcile_keys), "source_status": self.source_status_supported, "direction": self.direction_supported, "soc_ramp": self.soc_ramp, "precise_capacity": self.precise_capacity, "pack_config": self.pack_config_supported}


CENTRAL_V2_TELEMETRY_KEYS = (
    "RTCT",
    "RTCS",
    "BOOT",
    "INFO",
    "ISHN",
    "CFRESH",
    "IINS",
    "IFRESH",
    "VFRESH",
    "CDBG",
    "CAPA",
    "VPCK",
    "IPCK",
    "WPCK",
    "VCLV",
    "VCHV",
    "VCLN",
    "VCHN",
    "PSOC",
    "PSOH",
    "RCAP",
    "SVAL",
    "ICLK",
    "TCHT",
    "TCLT",
    "TCHN",
    "TCLN",
    "DCLA",
    "CCLA",
    "VLCK",
    "TLCK",
    "STAT",
    "VCEL",
    "BCAP",
    "BORD",
    "BDBG",
    "TEMP",
)


CENTRAL_V2_ALLOWED_COMMANDS = (
    "GET+RTCT",
    "GET+RTCS",
    "GET+CAPA",
    "GET+PSOC",
    "GET+RCAP",
    "GET+CDBG",
    "SET+BCAP=1",
    "SET+BCAP=0",
    "SET+BCLR=1",
    "GET+BCAP",
    "GET+BORD",
    "GET+BDBG",
)


CENTRAL_V2_PROFILE = FirmwareProfile(
    name="LE_BMS_A_V2_Central",
    baudrate=115200,
    cell_count=16,
    shunt_count=8,
    telemetry_keys=CENTRAL_V2_TELEMETRY_KEYS,
    allowed_commands=CENTRAL_V2_ALLOWED_COMMANDS,
)

# Explicit supported V1 model: no generic prefix/model fallback.
CENTRAL_V1_PROFILE = FirmwareProfile(
    name="LE_BMS_A_V1_Central", baudrate=115200, cell_count=16, shunt_count=8,
    telemetry_keys=tuple(key for key in CENTRAL_V2_TELEMETRY_KEYS if key not in {"RTCT", "RTCS", "TEMP", "TCHT", "TCLT", "TCHN", "TCLN", "BCAP", "BORD", "BDBG"}) + ("SOUR",),
    allowed_commands=("GET+CAPA", "GET+PSOC", "GET+RCAP", "GET+SOUR"),
    capture_supported=False, rtc_supported=False, temperature_source="external", current_source="legacy_raw_host",
    source_status_supported=True,
)


def negotiated_profile(model: str, caps: set[str]) -> FirmwareProfile | None:
    from dataclasses import replace
    schemas = caps & {"prms_v1", "prms_v2"}
    def schema(version):
        return version if "txn_prms" in caps and schemas == {"prms_" + version} else None
    if model == CENTRAL_V2_PROFILE.name:
        return replace(CENTRAL_V2_PROFILE, protection_profile=schema("v2"), soc_ramp="soc_ramp" in caps, precise_capacity="txn_pc10" in caps, hard_cutoffs_supported="txn_hprm" in caps,
                       operate_hold_reason={"txn_oper", "operate_hold_reason"}.issubset(caps), operate_readiness={"txn_oper","operate_readiness"}.issubset(caps), operation_supported=bool(schema("v2") and "txn_oper" in caps), source_status_supported="source_status" in caps, direction_supported="txn_sdir" in caps, pack_config_supported=bool({"txn_pcfg", "txn_pc10"} & caps))
    if model == CENTRAL_V1_PROFILE.name and {"source_status", "voltage_bmic", "current_legacy", "temperature_external"}.issubset(caps):
        return replace(
            CENTRAL_V1_PROFILE,
            protection_profile=schema("v1"), soc_ramp="soc_ramp" in caps, precise_capacity="txn_pc10" in caps, hard_cutoffs_supported="txn_hprm" in caps,
            operation_supported="txn_oper" in caps,
            operate_readiness={"txn_oper","operate_readiness"}.issubset(caps),
            operate_hold_reason={"txn_oper", "operate_hold_reason"}.issubset(caps),
            can2_diagnostics_supported="can2_diag" in caps,
            can2_auto_recover={"txn_oper", "can2_auto_recover"}.issubset(caps),
            can2_last_failure="can2_last_failure" in caps,
            legacy_counting={"legacy_counting", "txn_psoc"}.issubset(caps),
            victron_temperature_default_c=10 if "victron_temp_default_10c" in caps else None,
            experimental="experimental" in caps,
            rtc_supported="txn_rtct" in caps and "rtc_unsupported" not in caps,
            direction_supported="txn_sdir" in caps,
            pack_config_supported=bool({"txn_pcfg", "txn_pc10"} & caps),
        )
    return None
