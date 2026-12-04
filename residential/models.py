"""
Residential IP Pool Middleware - Data Models
定义住宅节点、国家分桶、统计信息及配置参数的标准化 Pydantic 数据模型
"""

import time
from typing import Dict, List, Optional, Any
from pydantic import BaseModel, Field


def country_code_to_flag(code: str) -> str:
    """将两字母国家代码转为对应的国旗 Emoji"""
    if not code or len(code) != 2:
        return "🌐"
    try:
        return "".join([chr(ord(c.upper()) + 127397) for c in code])
    except Exception:
        return "🌐"


COUNTRY_CN_NAMES: Dict[str, str] = {
    "JP": "日本", "US": "美国", "KR": "韩国", "TW": "中国台湾", "HK": "中国香港",
    "SG": "新加坡", "DE": "德国", "GB": "英国", "CA": "加拿大", "FR": "法国",
    "AU": "澳大利亚", "NL": "荷兰", "RU": "俄罗斯", "IN": "印度", "TH": "泰国",
    "VN": "越南", "MY": "马来西亚", "PH": "菲律宾", "ID": "印度尼西亚", "BR": "巴西",
    "TR": "土耳其", "UA": "乌克兰", "IT": "意大利", "ES": "西班牙", "PL": "波兰",
    "SE": "瑞典", "CH": "瑞士", "NO": "挪威", "FI": "芬兰", "ZA": "南非",
    "AR": "阿根廷", "CL": "智利", "CO": "哥伦比亚", "MX": "墨西哥", "EG": "埃及",
    "IL": "以色列", "AE": "阿联酋", "SA": "沙特阿拉伯", "NZ": "新西兰", "IE": "爱尔兰",
    "AT": "奥地利", "BE": "比利时", "CZ": "捷克", "DK": "丹麦", "GR": "希腊",
    "HU": "匈牙利", "PT": "葡萄牙", "RO": "罗马尼亚", "SK": "斯洛伐克", "BG": "保加利亚"
}


class ResidentialNode(BaseModel):
    node_id: str = Field(..., description="唯一节点标识，如 219.100.37.234:443")
    ip: str = Field(..., description="IP 地址")
    port: int = Field(443, description="连接端口")
    country_code: str = Field("UN", description="两字母国家代码")
    country_name: str = Field("Unknown", description="国家英文名")
    country_name_cn: str = Field("未知", description="国家中文名")
    country_flag: str = Field("🌐", description="国旗 Emoji")
    protocol: str = Field("tcp", description="主要传输协议 tcp / udp")
    score: int = Field(0, description="官方质量评分")
    ping_ms: int = Field(999, description="实时探测延迟 (毫秒)")
    speed_bps: int = Field(0, description="带宽速度 (bps)")
    speed_mbps: float = Field(0.0, description="带宽速度 (Mbps)")
    sessions: int = Field(0, description="当前在线会话数")
    uptime_hours: float = Field(0.0, description="连续在线时长 (小时)")
    operator: str = Field("", description="运营商/ISP/归属组织")
    message: str = Field("", description="节点公告或备注")
    ovpn_config_base64: str = Field("", description="Base64 编码的 OpenVPN 配置文件")
    is_alive: bool = Field(True, description="当前健康探活状态")
    fail_count: int = Field(0, description="连续探活失败次数")
    first_seen: int = Field(default_factory=lambda: int(time.time()), description="初次发现时间戳")
    last_seen: int = Field(default_factory=lambda: int(time.time()), description="最近在线时间戳")
    last_probe_time: int = Field(0, description="最近一次探活时间戳")
    net_type: str = Field("residential", description="网络类型 (residential/datacenter)")
    hostname: str = Field("", description="VPN Gate DDNS 主机名，如 vpn12345678")
    ddns_domain: str = Field("", description="VPN Gate DDNS 完整域名，如 vpn12345678.opengw.net")
    status: str = Field("active", description="节点生命周期状态: active 活跃热节点 / archived 归档冷节点")
    old_node_id: Optional[str] = Field(None, description="若测活或同步时检测到IP漂移，记录前序旧node_id")

    def to_dict(self, include_config: bool = False) -> Dict[str, Any]:
        """序列化字典，默认排除庞大的 ovpn_config_base64，将列表传输体积缩减 95%"""
        if include_config:
            return self.model_dump()
        return self.model_dump(exclude={"ovpn_config_base64"})


class CountryBucket(BaseModel):
    country_code: str
    country_name: str
    country_name_cn: str
    country_flag: str
    alive_count: int = 0
    total_count: int = 0
    min_ping_ms: int = 999
    avg_speed_mbps: float = 0.0


class ResidentialPoolStats(BaseModel):
    total_nodes: int = 0
    alive_nodes: int = 0
    dead_nodes: int = 0
    archived_nodes: int = 0
    countries_count: int = 0
    avg_ping_ms: int = 0
    last_collected_time: int = 0
    last_probed_time: int = 0
    last_archived_probed_time: int = 0
    is_collecting: bool = False
    is_probing: bool = False
    is_probing_archived: bool = False
    probe_progress: Dict[str, Any] = Field(default_factory=lambda: {
        "current": 0, "total": 0, "percentage": 0, "current_node": ""
    })
    target_status: Dict[str, Dict[str, Any]] = Field(default_factory=dict, description="目标保底国家当前达成看板状态")


class ResidentialConfig(BaseModel):
    sources: List[str] = Field(default_factory=lambda: [
        "http://www.vpngate.net/api/iphone/",
        "https://www.vpngate.net/api/iphone/"
    ], description="公开数据源与镜像站列表")
    probe_concurrency: int = Field(100, description="并发探活协程数 (默认 100)")
    probe_timeout_seconds: float = Field(3.0, description="TCP 握手探活超时时间 (秒)")
    probe_via_proxy: bool = Field(True, description="探活是否通过前置代理连接 (全球真实存活模式，解决国内防火墙阻断导致海外节点大面积失效)")
    max_fail_count: int = Field(3, description="连续探活失败判定淘汰阈值 (防抖保护)")
    auto_poll_interval_minutes: int = Field(20, description="后台定时抓取与探活周期 (分钟)")
    auto_poll_enabled: bool = Field(True, description="是否启用后台定时时间切片轮询")

    # 归档冷节点复活探活配置 (解决小国稀缺节点长期休眠后的自动复活)
    archived_probe_interval_days: int = Field(7, description="归档冷节点复活探活周期 (天，默认 7 天)")
    archived_probe_enabled: bool = Field(True, description="是否启用归档冷节点每周定期复活探活")
    last_archived_probed_time: int = Field(0, description="上次归档探活时间戳")
    
    # 目标国家量化保底需求 (默认：美英法墨德)
    target_countries: List[str] = Field(default_factory=lambda: ["US", "GB", "FR", "MX", "DE"], description="要求至少出现1个节点的强制目标国家代码列表")
    enforce_target_countries: bool = Field(True, description="是否启用严格量化模式：目标国家各至少有1个可用节点本次拉取才算完成")
    max_target_hunt_rounds: int = Field(8, description="目标国家最大追捕轮数 (默认 8 轮)")
    hunt_interval_seconds: float = Field(6.0, description="追捕轮询间隔秒数 (默认 6.0 秒)")

    # GitHub 导出与推送过滤规则
    export_max_ping_ms: int = Field(1000, description="导出允许的最大延迟 (毫秒，0 表示不限制)")
    export_min_speed_mbps: float = Field(5.0, description="导出允许的最小带宽 (Mbps，0 表示不限制)")
    export_max_nodes_per_country: int = Field(10, description="每个国家最多保留的优质节点数 (0 表示不限制)")
    export_country_whitelist: List[str] = Field(default_factory=list, description="导出目标国家白名单代码 (空表示所有国家)")
    export_max_total_nodes: int = Field(100, description="导出最大总节点数限制 (0 表示不限制)")
    export_prefer_tcp: bool = Field(True, description="导出时优先选择 TCP 节点以适配国内家庭宽带网络环境")
    export_max_age_seconds: int = Field(3600, description="导出节点的最大存活时效秒数 (默认 1 小时，超时未测活严禁导出)")
    export_preflight_check: bool = Field(True, description="导出前执行快速并发预检，剔除刚下线的节点")
