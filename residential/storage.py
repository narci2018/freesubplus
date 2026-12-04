"""
Residential IP Pool Middleware - SQLite Storage Layer
持久化层：全量存储节点元数据、探活历史、状态与系统设置
"""

import os
import sqlite3
import json
import time
from pathlib import Path
from typing import Dict, List, Optional, Any
from .models import ResidentialNode, ResidentialConfig

DATA_DIR = Path(os.environ.get("DATA_DIR", r"C:\Tools2\freesub\data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "residential_pool.db"


class StorageLayer:
    def __init__(self, db_path: Path = DB_PATH):
        self.db_path = db_path
        self._init_db()

    def _get_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 10000;")
        return conn

    def _init_db(self):
        with self._get_conn() as conn:
            conn.execute("PRAGMA journal_mode = DELETE;")
            conn.execute("PRAGMA synchronous = NORMAL;")
            cursor = conn.cursor()
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS residential_nodes (
                node_id TEXT PRIMARY KEY,
                ip TEXT NOT NULL,
                port INTEGER NOT NULL,
                country_code TEXT NOT NULL,
                country_name TEXT,
                country_name_cn TEXT,
                country_flag TEXT,
                protocol TEXT DEFAULT 'tcp',
                score INTEGER DEFAULT 0,
                ping_ms INTEGER DEFAULT 999,
                speed_bps INTEGER DEFAULT 0,
                speed_mbps REAL DEFAULT 0.0,
                sessions INTEGER DEFAULT 0,
                uptime_hours REAL DEFAULT 0.0,
                operator TEXT DEFAULT '',
                message TEXT DEFAULT '',
                ovpn_config_base64 TEXT DEFAULT '',
                is_alive INTEGER DEFAULT 1,
                fail_count INTEGER DEFAULT 0,
                first_seen INTEGER,
                last_seen INTEGER,
                last_probe_time INTEGER DEFAULT 0,
                net_type TEXT DEFAULT 'residential',
                hostname TEXT DEFAULT '',
                ddns_domain TEXT DEFAULT '',
                status TEXT DEFAULT 'active'
            );
            """)

            # 动态迁移检查：为已有表补充 hostname, ddns_domain 与 status 列
            cursor.execute("PRAGMA table_info(residential_nodes);")
            existing_cols = {col["name"] for col in cursor.fetchall()}
            if "hostname" not in existing_cols:
                cursor.execute("ALTER TABLE residential_nodes ADD COLUMN hostname TEXT DEFAULT '';")
            if "ddns_domain" not in existing_cols:
                cursor.execute("ALTER TABLE residential_nodes ADD COLUMN ddns_domain TEXT DEFAULT '';")
            if "status" not in existing_cols:
                cursor.execute("ALTER TABLE residential_nodes ADD COLUMN status TEXT DEFAULT 'active';")

            cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_country ON residential_nodes (country_code, is_alive);
            """)
            cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_hostname ON residential_nodes (hostname);
            """)
            cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_status ON residential_nodes (status);
            """)
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS residential_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """)
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS residential_pull_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp INTEGER NOT NULL,
                sources_count INTEGER DEFAULT 0,
                fetched_count INTEGER DEFAULT 0,
                new_nodes_count INTEGER DEFAULT 0,
                total_nodes INTEGER DEFAULT 0,
                duration_ms INTEGER DEFAULT 0,
                status TEXT DEFAULT 'success',
                error_message TEXT DEFAULT ''
            );
            """)
            cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_pull_history_ts ON residential_pull_history (timestamp DESC);
            """)
            conn.commit()

    def save_nodes(self, nodes: List[ResidentialNode]):
        """批量保存或更新节点"""
        if not nodes:
            return
        now = int(time.time())
        with self._get_conn() as conn:
            cursor = conn.cursor()
            for node in nodes:
                cursor.execute("""
                INSERT INTO residential_nodes (
                    node_id, ip, port, country_code, country_name, country_name_cn,
                    country_flag, protocol, score, ping_ms, speed_bps, speed_mbps,
                    sessions, uptime_hours, operator, message, ovpn_config_base64,
                    is_alive, fail_count, first_seen, last_seen, last_probe_time, net_type,
                    hostname, ddns_domain, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(node_id) DO UPDATE SET
                    country_code = excluded.country_code,
                    country_name = excluded.country_name,
                    country_name_cn = excluded.country_name_cn,
                    country_flag = excluded.country_flag,
                    score = excluded.score,
                    speed_bps = excluded.speed_bps,
                    speed_mbps = excluded.speed_mbps,
                    sessions = excluded.sessions,
                    uptime_hours = excluded.uptime_hours,
                    operator = excluded.operator,
                    message = excluded.message,
                    ovpn_config_base64 = CASE WHEN excluded.ovpn_config_base64 != '' THEN excluded.ovpn_config_base64 ELSE residential_nodes.ovpn_config_base64 END,
                    last_seen = excluded.last_seen,
                    hostname = CASE WHEN excluded.hostname != '' THEN excluded.hostname ELSE residential_nodes.hostname END,
                    ddns_domain = CASE WHEN excluded.ddns_domain != '' THEN excluded.ddns_domain ELSE residential_nodes.ddns_domain END,
                    status = excluded.status;
                """, (
                    node.node_id, node.ip, node.port, node.country_code, node.country_name,
                    node.country_name_cn, node.country_flag, node.protocol, node.score,
                    node.ping_ms, node.speed_bps, node.speed_mbps, node.sessions,
                    node.uptime_hours, node.operator, node.message, node.ovpn_config_base64,
                    1 if node.is_alive else 0, node.fail_count, node.first_seen,
                    node.last_seen, node.last_probe_time, node.net_type,
                    node.hostname, node.ddns_domain, getattr(node, "status", "active")
                ))
            conn.commit()

    def update_node_probe_result(self, node_id: str, is_alive: bool, ping_ms: int, fail_count: int, probe_time: int):
        """更新单个节点的探活状态"""
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("""
            UPDATE residential_nodes SET
                is_alive = ?,
                ping_ms = ?,
                fail_count = ?,
                last_probe_time = ?
            WHERE node_id = ?;
            """, (1 if is_alive else 0, ping_ms, fail_count, probe_time, node_id))
            conn.commit()

    def update_batch_probe_results(self, results: List[Dict[str, Any]]):
        """批量更新探活状态"""
        if not results:
            return
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.executemany("""
            UPDATE residential_nodes SET
                is_alive = :is_alive,
                ping_ms = :ping_ms,
                fail_count = :fail_count,
                last_probe_time = :last_probe_time,
                status = CASE WHEN :is_alive = 1 THEN 'active' ELSE status END
            WHERE node_id = :node_id;
            """, results)
            conn.commit()

    def get_all_nodes(self, status: Optional[str] = "active") -> List[ResidentialNode]:
        """读取节点列表，默认仅读取 active 活跃热节点进内存"""
        with self._get_conn() as conn:
            cursor = conn.cursor()
            if status:
                cursor.execute("SELECT * FROM residential_nodes WHERE status = ? ORDER BY is_alive DESC, ping_ms ASC;", (status,))
            else:
                cursor.execute("SELECT * FROM residential_nodes ORDER BY is_alive DESC, ping_ms ASC;")
            rows = cursor.fetchall()
            return [self._row_to_node(r) for r in rows]

    def count_archived_nodes(self) -> int:
        """统计归档休眠节点总数"""
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) FROM residential_nodes WHERE status = 'archived';")
            row = cursor.fetchone()
            return row[0] if row else 0

    def get_archived_nodes(self, limit: int = 500) -> List[ResidentialNode]:
        """获取休眠归档节点样本以执行低频复活探活"""
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM residential_nodes WHERE status = 'archived' ORDER BY last_seen DESC LIMIT ?;", (limit,))
            rows = cursor.fetchall()
            return [self._row_to_node(r) for r in rows]

    def resurrect_node(self, node_id: str, ping_ms: int = 200):
        """将归档休眠节点重新激活提升为 active 活跃状态"""
        now = int(time.time())
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("""
            UPDATE residential_nodes SET
                status = 'active',
                is_alive = 1,
                fail_count = 0,
                ping_ms = ?,
                last_seen = ?,
                last_probe_time = ?
            WHERE node_id = ?;
            """, (ping_ms, now, now, node_id))
            conn.commit()

    def get_node_by_id(self, node_id: str) -> Optional[ResidentialNode]:
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM residential_nodes WHERE node_id = ?;", (node_id,))
            row = cursor.fetchone()
            return self._row_to_node(row) if row else None

    def migrate_node_ip(self, old_node_id: str, new_node: ResidentialNode):
        """当相同 HostName 节点的物理 IP 发生漂移时，在数据库中平滑迁移并继承历史数据 (严格遵循节点绝对不删除原则，旧节点转冷库归档)"""
        if old_node_id and old_node_id != new_node.node_id:
            with self._get_conn() as conn:
                cursor = conn.cursor()
                # 严禁物理删除：将发生漂移的旧物理 IP 记录转入冷库休眠，永久保留资产
                cursor.execute("UPDATE residential_nodes SET status = 'archived', is_alive = 0 WHERE node_id = ?;", (old_node_id,))
                conn.commit()
        self.save_nodes([new_node])

    def purge_dead_nodes(self, max_fails: int = 3, protect_countries: Optional[List[str]] = None) -> int:
        """软淘汰：将连续探活失败达到阈值的节点转入 archived 归档休眠池，保留在磁盘中避免小国资产物理丢失"""
        with self._get_conn() as conn:
            cursor = conn.cursor()
            if protect_countries:
                placeholders = ",".join(["?"] * len(protect_countries))
                sql = f"""
                UPDATE residential_nodes SET status = 'archived', is_alive = 0
                WHERE status = 'active' AND (
                    (country_code NOT IN ({placeholders}) AND fail_count >= ?)
                    OR (country_code IN ({placeholders}) AND fail_count >= ?)
                );
                """
                cursor.execute(sql, (*protect_countries, max_fails, *protect_countries, max_fails * 3))
            else:
                cursor.execute("UPDATE residential_nodes SET status = 'archived', is_alive = 0 WHERE status = 'active' AND fail_count >= ?;", (max_fails,))
            archived_count = cursor.rowcount
            conn.commit()
            return archived_count

    def load_config(self) -> ResidentialConfig:
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT value FROM residential_settings WHERE key = 'config';")
            row = cursor.fetchone()
            if row:
                try:
                    data = json.loads(row["value"])
                    return ResidentialConfig(**data)
                except Exception:
                    pass
        default_cfg = ResidentialConfig()
        self.save_config(default_cfg)
        return default_cfg

    def record_pull_history(self, sources_count: int, fetched_count: int, new_nodes_count: int,
                            total_nodes: int, duration_ms: int, status: str = "success", error_message: str = ""):
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("""
            INSERT INTO residential_pull_history (
                timestamp, sources_count, fetched_count, new_nodes_count, total_nodes, duration_ms, status, error_message
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
            """, (int(time.time()), sources_count, fetched_count, new_nodes_count, total_nodes, duration_ms, status, error_message))
            conn.commit()

    def get_pull_history(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("""
            SELECT id, timestamp, sources_count, fetched_count, new_nodes_count, total_nodes, duration_ms, status, error_message
            FROM residential_pull_history ORDER BY timestamp DESC LIMIT ?;
            """, (limit,))
            rows = cursor.fetchall()
            return [dict(r) for r in rows]

    def clear_pull_history(self):
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM residential_pull_history;")
            conn.commit()

    def save_config(self, cfg: ResidentialConfig):
        with self._get_conn() as conn:
            cursor = conn.cursor()
            val_str = json.dumps(cfg.model_dump(), ensure_ascii=False)
            cursor.execute("""
            INSERT INTO residential_settings (key, value) VALUES ('config', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value;
            """, (val_str,))
            conn.commit()

    def _row_to_node(self, row: sqlite3.Row) -> ResidentialNode:
        cols = row.keys()
        return ResidentialNode(
            node_id=row["node_id"],
            ip=row["ip"],
            port=row["port"],
            country_code=row["country_code"],
            country_name=row["country_name"] or "Unknown",
            country_name_cn=row["country_name_cn"] or "未知",
            country_flag=row["country_flag"] or "🌐",
            protocol=row["protocol"] or "tcp",
            score=row["score"] or 0,
            ping_ms=row["ping_ms"] or 999,
            speed_bps=row["speed_bps"] or 0,
            speed_mbps=row["speed_mbps"] or 0.0,
            sessions=row["sessions"] or 0,
            uptime_hours=row["uptime_hours"] or 0.0,
            operator=row["operator"] or "",
            message=row["message"] or "",
            ovpn_config_base64=row["ovpn_config_base64"] or "",
            is_alive=bool(row["is_alive"]),
            fail_count=row["fail_count"] or 0,
            first_seen=row["first_seen"] or 0,
            last_seen=row["last_seen"] or 0,
            last_probe_time=row["last_probe_time"] or 0,
            net_type=row["net_type"] or "residential",
            hostname=row["hostname"] if "hostname" in cols and row["hostname"] else "",
            ddns_domain=row["ddns_domain"] if "ddns_domain" in cols and row["ddns_domain"] else "",
            status=row["status"] if "status" in cols and row["status"] else "active"
        )
