from apscheduler.schedulers.background import BackgroundScheduler
from web.config_mgr import config_mgr
from web.engine_runner import engine_runner, log_buffer
import time
import datetime
from typing import List, Dict, Any, Optional


class TaskScheduler:
    def __init__(self):
        self._scheduler = BackgroundScheduler()
        self._job_id = "freesub_periodic_update"

    def get_apscheduler(self):
        return self._scheduler

    def start(self):
        if not self._scheduler.running:
            self._scheduler.start()
            self.reschedule()
            log_buffer.write("[*] 定时任务调度器已启动")
            try:
                from web.prober_routes import sync_prober_scheduler
                sync_prober_scheduler()
            except Exception as e:
                log_buffer.write(f"[!] 同步 Prober 定时任务异常: {e}")

    def shutdown(self):
        if self._scheduler.running:
            self._scheduler.shutdown(wait=False)

    def reschedule(self):
        cfg = config_mgr.get_config().get("scheduler", {})
        enabled = cfg.get("enabled", True)
        hours = max(1, int(cfg.get("interval_hours", 6)))

        if self._scheduler.get_job(self._job_id):
            self._scheduler.remove_job(self._job_id)

        if enabled:
            self._scheduler.add_job(
                self._trigger_job,
                "interval",
                hours=hours,
                id=self._job_id,
                name="FreeSub 定时节点更新"
            )
            log_buffer.write(f"[*] 定时任务已配置: 每 {hours} 小时自动执行一次")
        else:
            log_buffer.write("[*] 定时任务已暂停")

    def _trigger_job(self):
        log_buffer.write("[*] ⏰ 触发定时自动测活任务...")
        engine_runner.run_pipeline_async()

    def get_all_tasks(self) -> List[Dict[str, Any]]:
        """获取全系统统一管理的全部定时任务列表"""
        tasks = []

        # 1. FreeSub 核心定时任务
        cfg = config_mgr.get_config().get("scheduler", {})
        core_enabled = cfg.get("enabled", True)
        core_hours = max(1, int(cfg.get("interval_hours", 6)))
        core_job = self._scheduler.get_job("freesub_periodic_update")
        core_next = core_job.next_run_time.strftime("%Y-%m-%d %H:%M:%S") if (core_job and core_job.next_run_time) else None
        
        tasks.append({
            "id": "freesub_periodic_update",
            "name": "FreeSub 全量订阅抓取与自动测活",
            "module": "core",
            "module_name": "FreeSub 核心引擎",
            "module_badge": "🚀 核心调度",
            "type": "interval_hours",
            "unit": "小时/次",
            "rule": f"每 {core_hours} 小时执行一次",
            "rule_value": core_hours,
            "enabled": core_enabled,
            "next_run_time": core_next,
            "last_status": cfg.get("last_status", "正常运行中"),
            "description": "定时从所有配置的订阅源拉取最新节点，进行深层真实网络并发测活、清洗与去重，并生成全格式订阅文件。"
        })

        # 2. Prober 任务
        try:
            from web.prober_routes import load_prober_config, load_custom_jobs
            prober_cfg = load_prober_config()
            
            # 2.1 原始节点更新任务
            raw_cron = prober_cfg.get("cron_raw", "0 0 * * 0")
            raw_enabled = prober_cfg.get("cron_raw_enabled", True)
            raw_job = self._scheduler.get_job("prober_update_job_raw")
            raw_next = raw_job.next_run_time.strftime("%Y-%m-%d %H:%M:%S") if (raw_job and raw_job.next_run_time) else None
            
            tasks.append({
                "id": "prober_update_job_raw",
                "name": "Prober 原始全量候选池定时抓取",
                "module": "prober",
                "module_name": "Prober 优选中心",
                "module_badge": "🌐 Prober优选",
                "type": "cron",
                "unit": "Cron 表达式",
                "rule": f"Cron: {raw_cron}",
                "rule_value": raw_cron,
                "enabled": raw_enabled,
                "next_run_time": raw_next,
                "last_status": "活跃",
                "description": "定时从多方高质量开源订阅源全量拉取数万原始候选 IP/域名，完成初筛并写入基础 GeoIP 节点池。"
            })

            # 2.2 优选池循环洗池与推送任务
            tested_cron = prober_cfg.get("cron_tested", "*/30 * * * *")
            tested_enabled = prober_cfg.get("cron_tested_enabled", True)
            tested_job = self._scheduler.get_job("prober_update_job_tested")
            tested_next = tested_job.next_run_time.strftime("%Y-%m-%d %H:%M:%S") if (tested_job and tested_job.next_run_time) else None
            
            tasks.append({
                "id": "prober_update_job_tested",
                "name": "Prober 优选池循环复测洗池 & 自动推送",
                "module": "prober",
                "module_name": "Prober 优选中心",
                "module_badge": "🌐 Prober优选",
                "type": "cron",
                "unit": "Cron 表达式",
                "rule": f"Cron: {tested_cron}",
                "rule_value": tested_cron,
                "enabled": tested_enabled,
                "next_run_time": tested_next,
                "last_status": "活跃",
                "description": "采用严格 TLS 握手与真实延迟阈值过滤失效/假活节点，并将最新优质存活节点自动推送至 EdgeTunnel / CFBox 等绑定的代理实例。"
            })

            # 2.3 Prober 守护看门狗任务
            watchdog_enabled = prober_cfg.get("watchdog_enabled", True)
            wd_job = self._scheduler.get_job("prober_unified_watchdog")
            wd_next = wd_job.next_run_time.strftime("%Y-%m-%d %H:%M:%S") if (wd_job and wd_job.next_run_time) else None
            
            tasks.append({
                "id": "prober_unified_watchdog",
                "name": "Prober 容错看门狗与自动恢复",
                "module": "prober",
                "module_name": "Prober 优选中心",
                "module_badge": "🛡️ 守护进程",
                "type": "fixed",
                "unit": "秒/次",
                "rule": "每 10 秒监控一次",
                "rule_value": 10,
                "enabled": watchdog_enabled,
                "next_run_time": wd_next,
                "last_status": "监控中",
                "description": "高可用守护进程：监控后台自建网段扫描进程与节点池健康状态，遇异常或未完成任务自动尝试无缝恢复。"
            })

            # 2.4 Prober 自定义扫描任务
            custom_jobs = load_custom_jobs()
            for jid, job in custom_jobs.items():
                c_cron = job.get("cron", "0 0 * * 0")
                c_enabled = job.get("enabled", True)
                c_job = self._scheduler.get_job(f"prober_custom_{jid}")
                c_next = c_job.next_run_time.strftime("%Y-%m-%d %H:%M:%S") if (c_job and c_job.next_run_time) else None
                country_label = job.get("country_name") or job.get("country", jid)
                tasks.append({
                    "id": f"prober_custom_{jid}",
                    "name": f"Prober 扫描 - {country_label} 网段定时扫描",
                    "module": "prober_custom",
                    "module_name": "Prober 自建扫描",
                    "module_badge": "🎯 自建扫描",
                    "type": "cron",
                    "unit": "Cron 表达式",
                    "rule": f"Cron: {c_cron}",
                    "rule_value": c_cron,
                    "enabled": c_enabled,
                    "next_run_time": c_next,
                    "last_status": "自建计划",
                    "description": f"对 {country_label} ({job.get('country')}) 的 {len(job.get('cidrs', []))} 个 CIDR 网段与指定端口进行定时主动发现与探活扫描。"
                })
        except Exception as e:
            print(f"[Scheduler] 加载 Prober 任务状态失败: {e}")

        # 3. 住宅 IP 模块任务
        try:
            from residential.routes import pool as res_pool
            res_cfg = res_pool.config
            
            # 3.1 住宅 IP 定时轮询采集与探活切片
            tasks.append({
                "id": "residential_auto_poll",
                "name": "全球住宅 IP 节点池定时采集与异步探活",
                "module": "residential",
                "module_name": "住宅 IP 中间件",
                "module_badge": "🏠 住宅IP",
                "type": "interval_minutes",
                "unit": "分钟/次",
                "rule": f"每 {res_cfg.auto_poll_interval_minutes} 分钟执行一次",
                "rule_value": res_cfg.auto_poll_interval_minutes,
                "enabled": res_cfg.auto_poll_enabled,
                "next_run_time": "时间切片后台轮询工作队列" if res_cfg.auto_poll_enabled else None,
                "last_status": "进行中" if res_pool.stats.is_probing or res_pool.stats.is_collecting else "空闲待命",
                "description": "后台时间切片轮询：周期性从全球住宅数据源采集节点增量，执行高并发异步 TCP 握手探活与失效节点软淘汰。"
            })

            # 3.2 住宅 IP 冷归档定期复活探活
            tasks.append({
                "id": "residential_archived_probe",
                "name": "住宅 IP 冷休眠归档池定期唤醒复活探活",
                "module": "residential",
                "module_name": "住宅 IP 中间件",
                "module_badge": "🏠 住宅IP",
                "type": "interval_days",
                "unit": "天/次",
                "rule": f"每 {res_cfg.archived_probe_interval_days} 天唤醒一次",
                "rule_value": res_cfg.archived_probe_interval_days,
                "enabled": res_cfg.archived_probe_enabled,
                "next_run_time": f"上次探测: {datetime.datetime.fromtimestamp(res_cfg.last_archived_probed_time).strftime('%Y-%m-%d %H:%M')}" if res_cfg.last_archived_probed_time else "尚未执行",
                "last_status": "唤醒探活中" if res_pool.stats.is_probing_archived else "待命",
                "description": "周期性对冷库归档池中休眠的淘汰节点进行低并发复活探活，连通节点将立即自动重新入库激活。"
            })
        except Exception as e:
            print(f"[Scheduler] 加载住宅 IP 任务状态失败: {e}")

        return tasks

    def toggle_task(self, task_id: str, enabled: bool) -> bool:
        """启用或停用指定的定时任务"""
        if task_id == "freesub_periodic_update":
            cfg = config_mgr.get_config().get("scheduler", {})
            cfg["enabled"] = enabled
            config_mgr.save_config({"scheduler": cfg})
            self.reschedule()
            return True

        if task_id in ("prober_update_job_raw", "prober_update_job_tested", "prober_unified_watchdog"):
            from web.prober_routes import load_prober_config, save_prober_config, sync_prober_scheduler
            key_map = {
                "prober_update_job_raw": "cron_raw_enabled",
                "prober_update_job_tested": "cron_tested_enabled",
                "prober_unified_watchdog": "watchdog_enabled"
            }
            save_prober_config({key_map[task_id]: enabled})
            sync_prober_scheduler()
            return True

        if task_id.startswith("prober_custom_"):
            custom_id = task_id.replace("prober_custom_", "")
            from web.prober_routes import load_custom_jobs, save_custom_jobs, sync_prober_scheduler
            jobs = load_custom_jobs()
            if custom_id in jobs:
                jobs[custom_id]["enabled"] = enabled
                save_custom_jobs(jobs)
                sync_prober_scheduler()
                return True

        if task_id == "residential_auto_poll":
            from residential.routes import pool as res_pool
            res_pool.update_config({"auto_poll_enabled": enabled})
            return True

        if task_id == "residential_archived_probe":
            from residential.routes import pool as res_pool
            res_pool.update_config({"archived_probe_enabled": enabled})
            return True

        return False

    def update_task_rule(self, task_id: str, rule_value: Any) -> bool:
        """更新指定定时任务的触发规则（间隔或Cron表达式）"""
        if task_id == "freesub_periodic_update":
            try:
                hours = max(1, min(72, int(rule_value)))
                cfg = config_mgr.get_config().get("scheduler", {})
                cfg["interval_hours"] = hours
                config_mgr.save_config({"scheduler": cfg})
                self.reschedule()
                return True
            except Exception:
                return False

        if task_id == "prober_update_job_raw":
            expr = str(rule_value).strip()
            if not expr:
                return False
            from web.prober_routes import save_prober_config, sync_prober_scheduler
            save_prober_config({"cron_raw": expr})
            sync_prober_scheduler()
            return True

        if task_id == "prober_update_job_tested":
            expr = str(rule_value).strip()
            if not expr:
                return False
            from web.prober_routes import save_prober_config, sync_prober_scheduler
            save_prober_config({"cron_tested": expr})
            sync_prober_scheduler()
            return True

        if task_id.startswith("prober_custom_"):
            custom_id = task_id.replace("prober_custom_", "")
            expr = str(rule_value).strip()
            if not expr:
                return False
            from web.prober_routes import load_custom_jobs, save_custom_jobs, sync_prober_scheduler
            jobs = load_custom_jobs()
            if custom_id in jobs:
                jobs[custom_id]["cron"] = expr
                save_custom_jobs(jobs)
                sync_prober_scheduler()
                return True

        if task_id == "residential_auto_poll":
            try:
                mins = max(5, min(1440, int(rule_value)))
                from residential.routes import pool as res_pool
                res_pool.update_config({"auto_poll_interval_minutes": mins})
                return True
            except Exception:
                return False

        if task_id == "residential_archived_probe":
            try:
                days = max(1, min(60, int(rule_value)))
                from residential.routes import pool as res_pool
                res_pool.update_config({"archived_probe_interval_days": days})
                return True
            except Exception:
                return False

        return False

    def trigger_task(self, task_id: str) -> Dict[str, Any]:
        """立即手动触发执行一次指定的定时任务"""
        import asyncio
        if task_id == "freesub_periodic_update":
            engine_runner.run_pipeline_async()
            return {"status": "ok", "message": "FreeSub 全量测活刷新任务已启动"}

        if task_id == "prober_update_job_raw":
            from web.prober_routes import run_update_raw
            run_update_raw()
            return {"status": "ok", "message": "Prober 原始节点全量抓取更新任务已在后台拉起"}

        if task_id == "prober_update_job_tested":
            from web.prober_routes import run_update_tested
            run_update_tested()
            return {"status": "ok", "message": "Prober 优选池洗池与自动推送任务已在后台拉起"}

        if task_id == "prober_unified_watchdog":
            from web.prober_routes import ensure_scanner_recovered, ensure_pool_tasks_recovered
            try:
                ensure_scanner_recovered()
                ensure_pool_tasks_recovered()
                return {"status": "ok", "message": "Prober 看门狗自检与异常恢复检查已成功执行"}
            except Exception as e:
                return {"status": "error", "message": f"看门狗检查异常: {e}"}

        if task_id.startswith("prober_custom_"):
            custom_id = task_id.replace("prober_custom_", "")
            from web.prober_routes import run_custom_job
            run_custom_job(custom_id)
            return {"status": "ok", "message": f"自建网段扫描任务 [{custom_id}] 已在后台启动"}

        if task_id == "residential_auto_poll":
            from residential.routes import pool as res_pool
            async def _run_res():
                await res_pool.collect_and_sync()
                await res_pool.probe_all()
            asyncio.create_task(_run_res())
            return {"status": "ok", "message": "全球住宅 IP 数据抓取与并发探活已启动"}

        if task_id == "residential_archived_probe":
            from residential.routes import pool as res_pool
            asyncio.create_task(res_pool.probe_archived_nodes())
            return {"status": "ok", "message": "住宅 IP 归档池冷节点唤醒复活探活已启动"}

        return {"status": "error", "message": f"未知的任务 ID: {task_id}"}


scheduler = TaskScheduler()
