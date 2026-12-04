"""
Residential IP Pool Middleware - Pool Manager
存储与分桶持久化管理层：内存高速索引、国家分桶组织、定时切片轮询与多维检索
"""

import asyncio
import base64
import re
import time
from typing import Dict, List, Optional, Any, Set
from .models import (
    ResidentialNode, CountryBucket, ResidentialPoolStats, ResidentialConfig,
    country_code_to_flag, COUNTRY_CN_NAMES
)
from .storage import StorageLayer
from .collector import NodeCollector, POISONED_IPS
from .prober import HealthProber, probe_single_node


def is_main_engine_running() -> bool:
    """检测 FreeSub 主订阅引擎是否正在高并发测活测速，避免不同任务并发争抢本地网络与代理"""
    try:
        from web.engine_runner import engine_runner
        return bool(engine_runner.is_running)
    except Exception:
        return False


class ResidentialPoolManager:
    _instance: Optional["ResidentialPoolManager"] = None

    @classmethod
    def get_instance(cls) -> "ResidentialPoolManager":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self):
        self.storage = StorageLayer()
        self.config: ResidentialConfig = self.storage.load_config()
        self.collector = NodeCollector(sources=self.config.sources)
        self.prober = HealthProber(
            concurrency=self.config.probe_concurrency,
            timeout=self.config.probe_timeout_seconds,
            use_proxy=self.config.probe_via_proxy
        )
        self.nodes: Dict[str, ResidentialNode] = {}
        self.hostname_to_node_ids: Dict[str, Set[str]] = {}
        self.country_buckets: Dict[str, Set[str]] = {}
        self.stats: ResidentialPoolStats = ResidentialPoolStats()
        self._lock = asyncio.Lock()
        self._global_probe_lock = asyncio.Lock()
        self._poll_task: Optional[asyncio.Task] = None

        self._load_from_storage()

    def _load_from_storage(self):
        saved_nodes = self.storage.get_all_nodes(status="active")
        self.nodes.clear()
        self.hostname_to_node_ids.clear()
        self.country_buckets.clear()
        for node in saved_nodes:
            self.nodes[node.node_id] = node
            if node.hostname:
                self.hostname_to_node_ids.setdefault(node.hostname, set()).add(node.node_id)
            self.country_buckets.setdefault(node.country_code, set()).add(node.node_id)
        self._refresh_stats_summary()

    def _refresh_stats_summary(self):
        total = len(self.nodes)
        alive = sum(1 for n in self.nodes.values() if n.is_alive)
        dead = total - alive
        countries = len(self.country_buckets)
        avg_ping = int(sum(n.ping_ms for n in self.nodes.values() if n.is_alive) / alive) if alive > 0 else 0

        self.stats.total_nodes = total
        self.stats.alive_nodes = alive
        self.stats.dead_nodes = dead
        self.stats.archived_nodes = self.storage.count_archived_nodes()
        self.stats.countries_count = countries
        self.stats.avg_ping_ms = avg_ping
        self.stats.last_archived_probed_time = self.config.last_archived_probed_time

        # 动态计算目标保底国家的达成状态 (美英法墨德等)
        target_status: Dict[str, Dict[str, Any]] = {}
        target_codes = self.config.target_countries or ["US", "GB", "FR", "MX", "DE"]
        for tc in target_codes:
            tc_upper = tc.strip().upper()
            if not tc_upper:
                continue
            nids = self.country_buckets.get(tc_upper, set())
            alive_count = sum(1 for nid in nids if nid in self.nodes and self.nodes[nid].is_alive)
            flag = country_code_to_flag(tc_upper)
            name_cn = COUNTRY_CN_NAMES.get(tc_upper, tc_upper)
            target_status[tc_upper] = {
                "country_code": tc_upper,
                "country_name_cn": name_cn,
                "country_flag": flag,
                "alive_count": alive_count,
                "total_count": len(nids),
                "satisfied": alive_count >= 1
            }
        self.stats.target_status = target_status

    def get_stats(self) -> Dict[str, Any]:
        self._refresh_stats_summary()
        return self.stats.model_dump()

    def get_countries(self) -> List[Dict[str, Any]]:
        """获取当前活跃国家分桶列表"""
        country_list: List[CountryBucket] = []
        for cc, nids in self.country_buckets.items():
            bucket_nodes = [self.nodes[nid] for nid in nids if nid in self.nodes]
            if not bucket_nodes:
                continue
            sample = bucket_nodes[0]
            alive_nodes = [n for n in bucket_nodes if n.is_alive]
            alive_count = len(alive_nodes)
            min_ping = min([n.ping_ms for n in alive_nodes]) if alive_nodes else 999
            avg_speed = round(sum(n.speed_mbps for n in alive_nodes) / alive_count, 2) if alive_count > 0 else 0.0

            country_list.append(CountryBucket(
                country_code=cc,
                country_name=sample.country_name,
                country_name_cn=sample.country_name_cn,
                country_flag=sample.country_flag,
                alive_count=alive_count,
                total_count=len(bucket_nodes),
                min_ping_ms=min_ping,
                avg_speed_mbps=avg_speed
            ))

        # 按存活节点数降序排列
        country_list.sort(key=lambda x: (x.alive_count, -x.min_ping_ms), reverse=True)
        return [c.model_dump() for c in country_list]

    def get_nodes(
        self,
        country: Optional[str] = None,
        alive_only: bool = True,
        search: Optional[str] = None,
        sort_by: str = "ping",
        limit: int = 30,
        offset: int = 0,
        include_config: bool = False,
        status: str = "active"
    ) -> Dict[str, Any]:
        """按国家、关键词检索节点，支持活跃热节点与归档休眠节点筛选"""
        candidate_nodes: List[ResidentialNode] = []
        if status == "archived":
            candidate_nodes = self.storage.get_archived_nodes(limit=1000)
            if country and country.upper() != "ALL":
                candidate_nodes = [n for n in candidate_nodes if n.country_code.upper() == country.upper()]
        elif status == "all":
            candidate_nodes = self.storage.get_all_nodes(status=None)
            if country and country.upper() != "ALL":
                candidate_nodes = [n for n in candidate_nodes if n.country_code.upper() == country.upper()]
        else:
            if country and country.upper() != "ALL":
                nids = self.country_buckets.get(country.upper(), set())
                candidate_nodes = [self.nodes[nid] for nid in nids if nid in self.nodes]
            else:
                candidate_nodes = list(self.nodes.values())

        if alive_only and status == "active":
            candidate_nodes = [n for n in candidate_nodes if n.is_alive]

        if search:
            kw = search.strip().lower()
            candidate_nodes = [
                n for n in candidate_nodes
                if kw in n.ip or kw in n.country_code.lower() or kw in n.country_name.lower()
                or kw in n.country_name_cn.lower() or kw in n.operator.lower()
            ]

        # 排序
        if sort_by == "speed":
            candidate_nodes.sort(key=lambda x: x.speed_bps, reverse=True)
        elif sort_by == "uptime":
            candidate_nodes.sort(key=lambda x: x.uptime_hours, reverse=True)
        elif sort_by == "score":
            candidate_nodes.sort(key=lambda x: x.score, reverse=True)
        elif sort_by == "recent":
            candidate_nodes.sort(key=lambda x: x.last_seen, reverse=True)
        else: # ping
            candidate_nodes.sort(key=lambda x: (0 if x.is_alive else 1, x.ping_ms))

        total_matched = len(candidate_nodes)
        paged_nodes = candidate_nodes[offset: offset + limit]

        return {
            "total": total_matched,
            "count": len(paged_nodes),
            "offset": offset,
            "limit": limit,
            "nodes": [n.to_dict(include_config=include_config) for n in paged_nodes]
        }

    def get_ovpn_plaintext(self, node_id: str, use_ddns: bool = False) -> Optional[str]:
        """提取特定节点的 OpenVPN 明文配置文件，支持动态域名自愈替换"""
        node = self.nodes.get(node_id)
        if not node or not node.ovpn_config_base64:
            return None
        try:
            raw_text = base64.b64decode(node.ovpn_config_base64).decode("utf-8", errors="ignore")
            if use_ddns and node.ddns_domain:
                # 将 remote <ip> <port> 替换为 remote <ddns_domain> <port>
                def _replace_remote(match):
                    return f"remote {node.ddns_domain} {match.group(1)}"
                raw_text = re.sub(r"^remote\s+[^\s]+\s+(\d+)", _replace_remote, raw_text, flags=re.MULTILINE)
            return raw_text
        except Exception:
            return None

    async def preflight_probe_export_candidates(self, top_n: int = 120) -> int:
        """在导出前对最优质的候选节点进行快速并发握手预检，剔除刚下线或被阻断的节点"""
        candidates = [
            n for n in self.nodes.values()
            if n.is_alive and n.ovpn_config_base64 and len(n.ovpn_config_base64) >= 100
        ]
        if not candidates:
            return 0
        prefer_tcp = getattr(self.config, "export_prefer_tcp", True)
        candidates.sort(key=lambda x: (
            0 if (prefer_tcp and x.protocol == "tcp") else (1 if prefer_tcp else 0),
            x.ping_ms,
            -x.speed_mbps
        ))
        probe_batch = candidates[:top_n]
        if probe_batch:
            # 采用 2.5 秒超时的轻量并发探活
            prober = HealthProber(concurrency=min(60, len(probe_batch)), timeout=2.5, use_proxy=self.config.probe_via_proxy)
            results = await prober.batch_probe(probe_batch)
            self.storage.update_batch_probe_results(results)
            alive_count = sum(1 for r in results if r["is_alive"])
            print(f"[ResidentialPool] [预检] 导出前瞬时预检完成：{len(probe_batch)} 个候选节点经实测复查，{alive_count} 个存活确认")
            return alive_count
        return 0

    def export_residential_json(self) -> Dict[str, Any]:
        """将当前存活且符合规则的节点及其完整连接配置导出为自包含的 JSON 文件"""
        now = int(time.time())
        max_age = getattr(self.config, "export_max_age_seconds", 3600)
        prefer_tcp = getattr(self.config, "export_prefer_tcp", True)

        # 0. 基础硬校验：必须处于存活状态 + 具备完整 OpenVPN 配置 + 时效 TTL 校验 (排除虚假/过期/污染节点)
        alive_nodes = [
            n for n in self.nodes.values()
            if n.is_alive
            and n.ip not in POISONED_IPS
            and n.ovpn_config_base64
            and len(n.ovpn_config_base64) >= 100
            and (max_age <= 0 or (n.last_probe_time > 0 and (now - n.last_probe_time) <= max_age))
        ]

        # 1. 最大延迟过滤 (排除默认 9999ms 未实测的节点)
        if self.config.export_max_ping_ms > 0:
            alive_nodes = [n for n in alive_nodes if n.ping_ms <= self.config.export_max_ping_ms and n.ping_ms < 9000]

        # 2. 最小带宽过滤
        if self.config.export_min_speed_mbps > 0:
            alive_nodes = [n for n in alive_nodes if n.speed_mbps >= self.config.export_min_speed_mbps]

        # 3. 国家白名单过滤
        if self.config.export_country_whitelist:
            wl = {c.strip().upper() for c in self.config.export_country_whitelist if c.strip()}
            if wl:
                alive_nodes = [n for n in alive_nodes if n.country_code.upper() in wl]

        # 排序策略：若开启 prefer_tcp，TCP 节点权重排在最前 (proto_rank=0, UDP 为 1)，同协议内按延迟升序、带宽降序
        def _sort_key(x: ResidentialNode):
            proto_rank = 0 if (prefer_tcp and x.protocol == "tcp") else (1 if prefer_tcp else 0)
            return (proto_rank, x.ping_ms, -x.speed_mbps)

        # 4. 按国家分组并限制单国最大节点数 (优先保留质量最好的节点)
        alive_nodes.sort(key=_sort_key)
        nodes_by_country: Dict[str, List[ResidentialNode]] = {}
        for n in alive_nodes:
            nodes_by_country.setdefault(n.country_code, []).append(n)

        filtered_nodes: List[ResidentialNode] = []
        max_per_country = self.config.export_max_nodes_per_country
        for c_code, c_nodes in nodes_by_country.items():
            if max_per_country > 0:
                filtered_nodes.extend(c_nodes[:max_per_country])
            else:
                filtered_nodes.extend(c_nodes)

        # 5. 全局最大总节点数限制
        filtered_nodes.sort(key=_sort_key)
        if self.config.export_max_total_nodes > 0:
            filtered_nodes = filtered_nodes[:self.config.export_max_total_nodes]

        # 计算导出集合中的国家聚合信息
        countries_map: Dict[str, Dict[str, Any]] = {}
        for n in filtered_nodes:
            c = n.country_code
            if c not in countries_map:
                countries_map[c] = {
                    "country_code": n.country_code,
                    "country_name": n.country_name,
                    "country_name_cn": n.country_name_cn,
                    "country_flag": n.country_flag,
                    "alive_count": 0,
                    "min_ping_ms": 9999,
                    "_speeds": []
                }
            countries_map[c]["alive_count"] += 1
            countries_map[c]["min_ping_ms"] = min(countries_map[c]["min_ping_ms"], n.ping_ms)
            countries_map[c]["_speeds"].append(n.speed_mbps)

        export_countries = []
        for c, item in countries_map.items():
            speeds = item.pop("_speeds")
            item["avg_speed_mbps"] = round(sum(speeds) / len(speeds), 2) if speeds else 0.0
            if item["min_ping_ms"] == 9999:
                item["min_ping_ms"] = 0
            export_countries.append(item)
        export_countries.sort(key=lambda x: x["alive_count"], reverse=True)

        from datetime import datetime, timezone
        utc_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

        nodes_list = []
        for n in filtered_nodes:
            ovpn_plain = self.get_ovpn_plaintext(n.node_id) or ""
            # 严格防线：若无法提取有效明文配置，坚决丢弃，绝不输出残缺节点
            if not ovpn_plain or len(ovpn_plain) < 50:
                continue

            # 校验配置内真实的 remote 声明
            m_remote = re.search(r"remote\s+([^\s]+)\s+(\d+)", ovpn_plain)
            real_host = m_remote.group(1).strip() if m_remote else n.ip
            real_port = int(m_remote.group(2).strip()) if m_remote else n.port
            if real_host in POISONED_IPS or n.ip in POISONED_IPS:
                continue

            # 严格使用配置内的真实权威物理 IP 与端口
            effective_ip = real_host if re.match(r"^\d+\.\d+\.\d+\.\d+$", real_host) else n.ip
            effective_port = real_port

            nodes_list.append({
                "node_id": f"{effective_ip}:{effective_port}",
                "ip": effective_ip,
                "port": effective_port,
                "country_code": n.country_code,
                "country_name": n.country_name,
                "country_name_cn": n.country_name_cn,
                "country_flag": n.country_flag,
                "protocol": n.protocol,
                "ping_ms": n.ping_ms,
                "speed_mbps": n.speed_mbps,
                "uptime_hours": n.uptime_hours,
                "sessions": n.sessions,
                "operator": n.operator,
                "is_alive": True,
                "last_seen": n.last_seen,
                "ovpn_config": ovpn_plain
            })

        data = {
            "version": "1.0",
            "updated_at": now,
            "updated_at_utc": utc_str,
            "total_alive": len(nodes_list),
            "countries_count": len(export_countries),
            "countries": export_countries,
            "nodes": nodes_list
        }

        # 写入 output 与 data/output 目录
        import json
        from pathlib import Path
        for base in [Path("output"), Path("data/output"), Path(r"C:\Tools2\freesub\output"), Path(r"C:\Tools2\freesub\data\output")]:
            try:
                base.mkdir(parents=True, exist_ok=True)
                target_file = base / "residential_nodes.json"
                with open(target_file, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
            except Exception:
                pass

        return data

    async def collect_and_sync(self) -> int:
        """
        从公开源抓取并同步写入池，支持目标国家闭环保底追捕机制与记录抓取历史。
        全流程受 _global_probe_lock 全局互斥锁与主测速引擎避让保护，防止网络拥塞误测。
        """
        if self._global_probe_lock.locked() or self.stats.is_collecting or self.stats.is_probing or self.stats.is_probing_archived:
            print("[ResidentialPool] [提示] 测活/拉取任务正在运行中，已自动避让跳过重复触发。")
            return 0
        if is_main_engine_running():
            print("[ResidentialPool] [提示] FreeSub 主订阅测活测速引擎正在执行中，已自动避让以防并发网络干扰。")
            return 0

        async with self._global_probe_lock:
            async with self._lock:
                self.stats.is_collecting = True
                start_t = time.time()
                new_nodes_count = 0
                err_msg = ""
                status_str = "success"
                total_fetched = 0

                try:
                    from .prober import get_front_proxy
                    proxy_url = get_front_proxy() if self.config.probe_via_proxy else None

                    target_codes = [c.strip().upper() for c in (self.config.target_countries or ["US", "GB", "FR", "MX", "DE"]) if c.strip()]
                    enforce_targets = self.config.enforce_target_countries and bool(target_codes)
                    max_rounds = self.config.max_target_hunt_rounds if enforce_targets else 1

                    # 阶段 0: 优先通过前置代理并发探活本地已有目标国家节点，秒级满足已有目标
                    if enforce_targets:
                        candidates_to_probe = []
                        for tc in target_codes:
                            nids = self.country_buckets.get(tc, set())
                            for nid in list(nids):
                                node = self.nodes.get(nid)
                                if node and not node.is_alive:
                                    candidates_to_probe.append(node)
                        if candidates_to_probe:
                            stage0_results = await self.prober.batch_probe(candidates_to_probe)
                            self.storage.update_batch_probe_results(stage0_results)
                        self._refresh_stats_summary()

                    # 多轮追捕循环
                    for round_idx in range(1, max_rounds + 1):
                        missing = []
                        if enforce_targets:
                            self._refresh_stats_summary()
                            missing = [c for c in target_codes if not self.stats.target_status.get(c, {}).get("satisfied", False)]
                            if not missing and round_idx > 1:
                                print(f"[ResidentialPool] 目标国家已全量满足 (US, GB, FR, MX, DE 等)，提前完成追捕")
                                break
                            if missing:
                                print(f"[ResidentialPool] 第 {round_idx}/{max_rounds} 轮采集，缺失目标国家: {missing}")

                        raw_nodes = await self.collector.fetch_all(self.config.sources)
                        total_fetched += len(raw_nodes)

                        round_new_target_nodes = []
                        reconnected_nodes = []
                        round_new_nodes = []
                        if raw_nodes:
                            for n in raw_nodes:
                                nid = n.node_id
                                hname = n.hostname

                                # 1. 原 IP:Port 节点已存在于内存活跃池中
                                if nid in self.nodes:
                                    existing = self.nodes[nid]
                                    existing.last_seen = n.last_seen
                                    existing.score = n.score
                                    existing.speed_bps = n.speed_bps
                                    existing.speed_mbps = n.speed_mbps
                                    existing.sessions = n.sessions
                                    existing.uptime_hours = n.uptime_hours
                                    if n.hostname:
                                        existing.hostname = n.hostname
                                        existing.ddns_domain = n.ddns_domain
                                        self.hostname_to_node_ids.setdefault(n.hostname, set()).add(nid)
                                    if n.ovpn_config_base64:
                                        existing.ovpn_config_base64 = n.ovpn_config_base64
                                    # 若之前处于下线失效状态，现在重新出现在数据源中，加入复活候选实测 (绝不免测置活)
                                    if not existing.is_alive:
                                        reconnected_nodes.append(existing)
                                    if enforce_targets and n.country_code in missing and not existing.is_alive:
                                        round_new_target_nodes.append(existing)
                                else:
                                    # 2. 全新节点或冷库休眠节点重现 (初始 is_alive=False, ping_ms=9999，必须实测探活，绝不覆盖删除已有节点)
                                    new_nodes_count += 1
                                    self.nodes[nid] = n
                                    if n.hostname:
                                        self.hostname_to_node_ids.setdefault(n.hostname, set()).add(nid)
                                    self.country_buckets.setdefault(n.country_code, set()).add(nid)
                                    round_new_nodes.append(n)
                                    if enforce_targets and n.country_code in missing:
                                        round_new_target_nodes.append(n)

                            # 对本轮捕获到的所有新收录节点、目标国家缺口节点以及重连复活节点执行并发批量测活
                            quick_nodes_dict = {x.node_id: x for x in (round_new_target_nodes + reconnected_nodes + round_new_nodes)}
                            quick_nodes = list(quick_nodes_dict.values())
                            if quick_nodes:
                                quick_results = await self.prober.batch_probe(quick_nodes)
                                self.storage.update_batch_probe_results(quick_results)

                            # 仅针对本轮有变动或新增的节点增量写入数据库，彻底规避每轮循环重复写入全量节点带来的磁盘IO暴增
                            changed_round_nodes = list(quick_nodes_dict.values())
                            if changed_round_nodes:
                                self.storage.save_nodes(changed_round_nodes)
                            self.stats.last_collected_time = int(time.time())

                        self._refresh_stats_summary()

                        if enforce_targets:
                            missing = [c for c in target_codes if not self.stats.target_status.get(c, {}).get("satisfied", False)]
                            if not missing:
                                print(f"[ResidentialPool] 第 {round_idx} 轮采集后目标国家已全部达标！本次拉取顺利完成！")
                                break
                            if round_idx < max_rounds:
                                await asyncio.sleep(self.config.hunt_interval_seconds)

                    # 抓取流程完成，若启用了导出预检，对最优候选执行一次瞬时预检
                    if getattr(self.config, "export_preflight_check", True):
                        await self.preflight_probe_export_candidates(top_n=max(100, self.config.export_max_total_nodes + 20))

                    # 最终执行一次完整持久化与 JSON 导出
                    self.storage.save_nodes(list(self.nodes.values()))
                    self.export_residential_json()
                    return total_fetched
                except Exception as e:
                    status_str = "failed"
                    err_msg = str(e)
                    raise
                finally:
                    duration_ms = int((time.time() - start_t) * 1000)
                    self.stats.is_collecting = False
                    try:
                        self.storage.record_pull_history(
                            sources_count=len(self.config.sources),
                            fetched_count=total_fetched,
                            new_nodes_count=new_nodes_count,
                            total_nodes=len(self.nodes),
                            duration_ms=duration_ms,
                            status=status_str,
                            error_message=err_msg
                        )
                    except Exception as log_err:
                        print(f"[ResidentialPool] 记录抓取历史异常: {log_err}")

    async def probe_all(self) -> Dict[str, Any]:
        """批量全量探活，受全局锁与主测速引擎避让保护"""
        if self._global_probe_lock.locked() or self.stats.is_probing or self.stats.is_probing_archived or self.stats.is_collecting:
            return {"status": "busy", "message": "其他网络测活或拉取任务正在执行中，已自动避让以防止并发网络干扰造成误测"}
        if is_main_engine_running():
            return {"status": "busy", "message": "FreeSub 主测活测速引擎正在执行任务，已自动避让以保障网络带宽与测试精度"}

        async with self._global_probe_lock:
            self.stats.is_probing = True
            self.stats.probe_progress = {"current": 0, "total": len(self.nodes), "percentage": 0, "current_node": "准备中..."}

            try:
                nodes_to_probe = list(self.nodes.values())
                total = len(nodes_to_probe)

                def on_progress(current: int, total_count: int, cur_node: str):
                    pct = int(current / total_count * 100) if total_count > 0 else 0
                    self.stats.probe_progress = {
                        "current": current,
                        "total": total_count,
                        "percentage": pct,
                        "current_node": cur_node
                    }

                self.prober.concurrency = self.config.probe_concurrency
                self.prober.timeout = self.config.probe_timeout_seconds
                self.prober.use_proxy = self.config.probe_via_proxy
                results = await self.prober.batch_probe(nodes_to_probe, progress_callback=on_progress)

                # 持久化回写与 IP 漂移自动自愈 (严格遵循节点只加不减原则，旧物理 IP 永久留存冷库)
                for r in results:
                    old_nid = r.get("old_node_id")
                    new_nid = r.get("node_id")
                    if old_nid and old_nid != new_nid:
                        node = self.nodes.pop(old_nid, None)
                        if node:
                            if node.country_code in self.country_buckets:
                                self.country_buckets[node.country_code].discard(old_nid)
                            self.storage.migrate_node_ip(old_nid, node)
                            self.nodes[new_nid] = node
                            if node.hostname:
                                self.hostname_to_node_ids.setdefault(node.hostname, set()).add(new_nid)
                            self.country_buckets.setdefault(node.country_code, set()).add(new_nid)
                            print(f"[ResidentialPool] [自愈] 探活引擎捕获 IP 漂移 (原IP已入冷库安全封存): {old_nid} -> {new_nid}")

                self.storage.update_batch_probe_results(results)
                self.stats.last_probed_time = int(time.time())
                self._refresh_stats_summary()
                self.export_residential_json()

                alive_count = sum(1 for r in results if r["is_alive"])
                return {
                    "status": "success",
                    "total": total,
                    "alive": alive_count,
                    "dead": total - alive_count
                }
            finally:
                self.stats.is_probing = False
                self.stats.probe_progress["current_node"] = "完成"

    async def probe_single(self, node_id: str) -> Optional[Dict[str, Any]]:
        """单独探活指定节点"""
        node = self.nodes.get(node_id)
        if not node:
            return None
        from .prober import get_front_proxy
        proxy_url = get_front_proxy() if self.config.probe_via_proxy else None
        is_alive = await probe_single_node(node, timeout=self.config.probe_timeout_seconds, proxy_url=proxy_url)
        old_nid = node.old_node_id
        if old_nid and old_nid != node.node_id:
            self.nodes.pop(old_nid, None)
            if node.country_code in self.country_buckets:
                self.country_buckets[node.country_code].discard(old_nid)
            self.storage.migrate_node_ip(old_nid, node)
            self.nodes[node.node_id] = node
            if node.hostname:
                self.hostname_to_node_ids.setdefault(node.hostname, set()).add(node.node_id)
            self.country_buckets.setdefault(node.country_code, set()).add(node.node_id)
            print(f"[ResidentialPool] [自愈] 单点探活捕获 IP 漂移 (原IP已入冷库安全封存): {old_nid} -> {node.node_id}")

        self.storage.update_node_probe_result(
            node.node_id, node.is_alive, node.ping_ms, node.fail_count, node.last_probe_time
        )
        self._refresh_stats_summary()
        return {
            "node_id": node.node_id,
            "is_alive": node.is_alive,
            "ping_ms": node.ping_ms,
            "fail_count": node.fail_count,
            "last_probe_time": node.last_probe_time
        }

    def purge_dead_nodes(self, max_fails: Optional[int] = None) -> int:
        """根据连续失败次数阈值淘汰死节点，并对稀有国家与目标国家实施休眠保底保护"""
        threshold = max_fails if max_fails is not None else self.config.max_fail_count
        to_delete = []
        target_set = set(self.config.target_countries or ["US", "GB", "FR", "MX", "DE"])
        for nid, n in self.nodes.items():
            # 稀缺小众国家或目标追捕国家保护：给予 3 倍淘汰容忍度，允许长期休眠，等待重上线
            c_count = len(self.country_buckets.get(n.country_code, set()))
            is_protected = (n.country_code in target_set) or (c_count <= 3)
            eff_thresh = max(threshold * 3, 9) if is_protected else threshold
            if n.fail_count >= eff_thresh:
                to_delete.append(nid)

        for nid in to_delete:
            node = self.nodes.pop(nid, None)
            if node:
                if node.hostname and node.hostname in self.hostname_to_node_ids:
                    self.hostname_to_node_ids[node.hostname].discard(nid)
                    if not self.hostname_to_node_ids[node.hostname]:
                        del self.hostname_to_node_ids[node.hostname]
                if node.country_code in self.country_buckets:
                    self.country_buckets[node.country_code].discard(nid)
                    if not self.country_buckets[node.country_code]:
                        del self.country_buckets[node.country_code]

        deleted_in_db = self.storage.purge_dead_nodes(threshold, protect_countries=list(target_set))
        self._refresh_stats_summary()
        return len(to_delete)

    def update_config(self, cfg_data: Dict[str, Any]) -> ResidentialConfig:
        if "target_countries" in cfg_data:
            tc_raw = cfg_data["target_countries"]
            if isinstance(tc_raw, str):
                cfg_data["target_countries"] = [
                    c.strip().upper() for c in tc_raw.replace("，", ",").split(",") if c.strip()
                ]
            elif isinstance(tc_raw, list):
                cfg_data["target_countries"] = [
                    str(c).strip().upper() for c in tc_raw if str(c).strip()
                ]

        for k, v in cfg_data.items():
            if hasattr(self.config, k):
                setattr(self.config, k, v)
        self.storage.save_config(self.config)
        self.collector.sources = self.config.sources
        self.prober.concurrency = self.config.probe_concurrency
        self.prober.timeout = self.config.probe_timeout_seconds
        self.prober.use_proxy = self.config.probe_via_proxy
        self._refresh_stats_summary()
        self.export_residential_json()
        return self.config

    async def probe_archived_nodes(self, max_nodes: int = 500) -> Dict[str, Any]:
        """批量对归档休眠池执行低负载复活探活，测通的节点自动重回活跃池，受全局锁与主测速引擎避让保护"""
        if self._global_probe_lock.locked() or self.stats.is_probing_archived or self.stats.is_probing or self.stats.is_collecting:
            return {"status": "busy", "message": "其他网络测活或拉取任务正在执行中，已自动避让以防止并发网络干扰"}
        if is_main_engine_running():
            return {"status": "busy", "message": "FreeSub 主测活测速引擎正在执行任务，已自动避让以保障网络带宽与测试精度"}

        async with self._global_probe_lock:
            self.stats.is_probing_archived = True
            archived_candidates = self.storage.get_archived_nodes(limit=max_nodes)
            total = len(archived_candidates)
            resurrected_count = 0

            if total == 0:
                self.stats.is_probing_archived = False
                return {"status": "success", "total": 0, "resurrected": 0, "message": "当前暂无归档休眠节点"}

            print(f"[ResidentialPool] [探活] 开始执行归档休眠节点复活探活，候选样本数: {total}...")
            try:
                # 限制并发为 20，温和探测避免影响常规业务与代理网络
                self.prober.concurrency = min(20, self.config.probe_concurrency)
                self.prober.timeout = self.config.probe_timeout_seconds
                self.prober.use_proxy = self.config.probe_via_proxy

                results = await self.prober.batch_probe(archived_candidates)
                for r in results:
                    old_nid = r.get("old_node_id") or r["node_id"]
                    nid = r["node_id"]
                    if r["is_alive"]:
                        if old_nid != nid:
                            # 归档节点通过 DDNS 复活时捕获到 IP 漂移
                            old_node = self.storage.get_node_by_id(old_nid)
                            if old_node:
                                old_node.ip = nid.split(":")[0]
                                old_node.node_id = nid
                                old_node.status = "active"
                                self.storage.migrate_node_ip(old_nid, old_node)
                                print(f"[ResidentialPool] [自愈] 归档节点通过 DDNS 成功捕获 IP 漂移并自愈复活: {old_nid} -> {nid}")
                        # 成功复活！在数据库提升为 active 并热注入内存池
                        self.storage.resurrect_node(nid, ping_ms=r["ping_ms"])
                        node = self.storage.get_node_by_id(nid)
                        if node:
                            self.nodes[nid] = node
                            if node.hostname:
                                self.hostname_to_node_ids.setdefault(node.hostname, set()).add(nid)
                            self.country_buckets.setdefault(node.country_code, set()).add(nid)
                            resurrected_count += 1
                            print(f"[ResidentialPool] 🌟 归档节点成功唤醒复活! 节点: {nid} (原: {old_nid}) | 延迟: {node.ping_ms}ms | 国家: {node.country_code}")
                    else:
                        self.storage.update_node_probe_result(
                            old_nid, False, r["ping_ms"], r["fail_count"], r["last_probe_time"]
                        )

                self.config.last_archived_probed_time = int(time.time())
                self.storage.save_config(self.config)
                self._refresh_stats_summary()
                self.export_residential_json()

                return {
                    "status": "success",
                    "total": total,
                    "resurrected": resurrected_count,
                    "still_dead": total - resurrected_count,
                    "message": f"复活探活完成：共探测 {total} 个归档节点，成功复活 {resurrected_count} 个"
                }
            finally:
                self.stats.is_probing_archived = False

    def start_scheduler(self):
        """启动后台定时时间切片轮询"""
        if self._poll_task is None or self._poll_task.done():
            self._poll_task = asyncio.create_task(self._scheduler_loop())

    async def _scheduler_loop(self):
        """后台轮询切片工作线程"""
        # 初次启动时如果节点为空，主动采集一次
        if not self.nodes:
            print("[ResidentialPool] 初始节点池为空，立即执行初次数据采集...")
            try:
                await self.collect_and_sync()
                # 随后自动批量探活
                await self.probe_all()
            except Exception as e:
                print(f"[ResidentialPool] 初次初始化采集异常: {e}")

        while True:
            try:
                interval_secs = max(5, self.config.auto_poll_interval_minutes) * 60
                await asyncio.sleep(interval_secs)
                if self.config.auto_poll_enabled:
                    print(f"[ResidentialPool] 触发定时采集与探活切片轮询...")
                    await self.collect_and_sync()
                    await self.probe_all()
                    # 软淘汰连续超限的死节点转入归档池
                    purged = self.purge_dead_nodes()
                    if purged > 0:
                        print(f"[ResidentialPool] 自动软淘汰死节点转入归档池: {purged} 个")

                    # 归档冷节点每周定期唤醒复活探活 (默认 7 天)
                    if self.config.archived_probe_enabled:
                        now_ts = int(time.time())
                        probe_interval_secs = max(1, self.config.archived_probe_interval_days) * 86400
                        if (now_ts - self.config.last_archived_probed_time) >= probe_interval_secs:
                            print(f"[ResidentialPool] 达到周期阈值 ({self.config.archived_probe_interval_days}天)，触发归档冷节点自动唤醒复活探活...")
                            await self.probe_archived_nodes()
            except asyncio.CancelledError:
                break
            except Exception as e:
                print(f"[ResidentialPool] 定时轮询切片异常: {e}")
                await asyncio.sleep(60)
