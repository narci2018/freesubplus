import os
import sys
import time
import queue
import threading
import traceback
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR / "scripts"))

from web.config_mgr import config_mgr
from web.cf_optimizer import cf_optimizer


class LogBuffer:
    def __init__(self, max_lines=2000):
        self.max_lines = max_lines
        self.lines = []
        self.lock = threading.Lock()
        self._subscribers = []

    def write(self, msg: str):
        text = str(msg).strip()
        if not text:
            return
        timestamp = datetime.now().strftime("%H:%M:%S")
        formatted = f"[{timestamp}] {text}"
        with self.lock:
            self.lines.append(formatted)
            if len(self.lines) > self.max_lines:
                self.lines.pop(0)
            # 通知 SSE 订阅者
            for q in list(self._subscribers):
                try:
                    q.put_nowait(formatted)
                except Exception:
                    pass

    def get_recent(self, count=100):
        with self.lock:
            return list(self.lines[-count:])

    def subscribe(self) -> queue.Queue:
        q = queue.Queue(maxsize=100)
        with self.lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue):
        with self.lock:
            if q in self._subscribers:
                self._subscribers.remove(q)


log_buffer = LogBuffer()


class StdOutRedirector:
    def __init__(self, original_stdout, log_buf):
        self.original_stdout = original_stdout
        self.log_buf = log_buf
        self._line_buf = ""

    def write(self, data):
        try:
            self.original_stdout.write(data)
            self.original_stdout.flush()
        except Exception:
            pass
        self._line_buf += data
        while "\n" in self._line_buf:
            line, self._line_buf = self._line_buf.split("\n", 1)
            line = line.strip()
            if line:
                self.log_buf.write(line)

    def flush(self):
        try:
            self.original_stdout.flush()
        except Exception:
            pass
        if self._line_buf.strip():
            self.log_buf.write(self._line_buf.strip())
            self._line_buf = ""


def check_and_normalize_proxy(proxy_url: str):
    """
    检查前置代理连通性，自动兼容 Docker 容器网络 (127.0.0.1 -> host.docker.internal)，
    返回 (is_alive, usable_url, message)
    """
    if not proxy_url or not proxy_url.strip():
        return False, "", "未配置前置代理"

    import socket, re
    p_str = proxy_url.strip()
    m = re.match(r"^(socks5h?|socks4a?|http|https)://([^:/]+):(\d+)", p_str)
    if not m:
        return False, p_str, "代理 URL 格式无效"

    scheme, host, port_str = m.groups()
    port = int(port_str)

    candidates = [host]
    is_docker = os.path.exists("/.dockerenv") or os.environ.get("DATA_DIR") == "/app/data"
    if is_docker and host in ("127.0.0.1", "localhost"):
        # 容器内 127.0.0.1 无法访问宿主机，优先转换为宿主机网关
        candidates = ["host.docker.internal", "172.17.0.1", host]

    for chost in candidates:
        try:
            with socket.create_connection((chost, port), timeout=1.5):
                real_url = p_str.replace(f"//{host}:", f"//{chost}:")
                return True, real_url, f"连通成功 ({chost}:{port})"
        except Exception:
            continue

    return False, p_str, f"无法连接到代理服务 ({host}:{port})，连接超时或被拒绝"


class EngineRunner:
    def __init__(self):
        self.is_running = False
        self.current_stage = "idle"
        self.last_run_time = None
        self.progress = {"current": 0, "total": 0, "percentage": 0}
        self._lock = threading.Lock()

    def get_status(self) -> dict:
        cfg = config_mgr.get_config()
        sched = cfg.get("scheduler", {})
        return {
            "is_running": self.is_running,
            "current_stage": self.current_stage,
            "progress": self.progress,
            "last_run": sched.get("last_run"),
            "last_status": sched.get("last_status", "就绪"),
            "last_duration_s": sched.get("last_duration_s", 0),
            "last_node_count": sched.get("last_node_count", 0),
            "last_residential_count": sched.get("last_residential_count", 0),
        }

    def run_pipeline_async(self):
        with self._lock:
            if self.is_running:
                return False, "测活任务已在后台运行中"
            self.is_running = True
            self.current_stage = "starting"

        threading.Thread(target=self._execute, daemon=True).start()
        return True, "测活流水线已启动"

    def _execute(self):
        t0 = time.time()
        old_stdout = sys.stdout
        sys.stdout = StdOutRedirector(old_stdout, log_buffer)
        log_buffer.write("🚀 === 开始执行 FreeSub 本地测活流水线 ===")

        try:
            import main_v2 as mv

            # 1. 动态覆盖配置
            output_dir = config_mgr.get_output_dir()
            mv.OUTPUT_DIR = str(output_dir)
            mv.COUNTRY_DIR = str(output_dir / "by-country")
            mv.RESIDENTIAL_COUNTRY_DIR = str(output_dir / "residential-by-country")

            cfg = config_mgr.get_config()
            active_urls = config_mgr.get_active_source_urls()
            mv.SOURCE_URLS = active_urls
            front_proxy = cfg.get("network", {}).get("front_proxy", "").strip()

            fetch_proxy = None
            if front_proxy:
                proxy_ok, real_proxy, msg = check_and_normalize_proxy(front_proxy)
                if proxy_ok:
                    fetch_proxy = real_proxy
                    log_buffer.write(f"[*] 上游订阅源抓取代理就绪: {real_proxy} ({msg})")
                else:
                    log_buffer.write(f"[!] 警告: 订阅源抓取代理 {front_proxy} 检测不可达 ({msg})，拉取将自动使用直连/镜像加速")

            # 节点测活测速严格 100% 直连测试，绝不使用代理
            os.environ.pop("FRONT_PROXY", None)
            os.environ["NODE_TEST_DETOUR"] = "0"
            log_buffer.write("[*] 【本地网络 100% 直连测活模式】节点测延迟测速严格直连，测出本地网络真实可用性与速度")

            # 自定义动态命名函数
            def custom_make_node_name(item, idx, force_residential=False):
                cc = item["country"]
                flag = mv.get_country_flag(cc)
                cname = mv.COUNTRY_NAMES.get(cc, cc)

                lat = item.get("latency_ms") or 0
                lat_str = f"{int(lat)}ms" if lat > 0 else "0ms"

                bps = item.get("speed_bps") or 0
                mbps = (bps * 8) / 1_000_000
                spd_str = f"{round(mbps)}Mbps" if mbps >= 1 else (f"{mbps:.1f}Mbps" if mbps > 0 else "0Mbps")

                proto_label = mv.PROTOCOL_LABELS.get(item.get("proto", ""), item.get("proto", "").upper())

                tmpl = cfg.get("naming_rule", {}).get("template", "{flag} {cname} {idx:02d} - {lat_str}-{spd_str}")
                try:
                    name = tmpl.format(
                        flag=flag, cname=cname, country=cname, cc=cc,
                        idx=idx, tag="", risk_tag="",
                        lat_str=lat_str, latency=lat_str,
                        spd_str=spd_str, speed=spd_str,
                        proto=proto_label
                    )
                    return name
                except Exception:
                    return f"{flag} {cname} {idx:02d} - {lat_str}-{spd_str}"

            mv.make_node_name = custom_make_node_name

            # 2. 准备运行环境 (sing-box 内核 / GeoLite 数据库)
            self.current_stage = "preparing"
            log_buffer.write("[*] 检查内核及 GeoLite2 离线库...")
            mv.ensure_directories()
            mv.setup_environment()

            # 3. 抓取订阅源
            self.current_stage = "fetching"
            proxy_hint = f" (前置抓取代理: {fetch_proxy})" if fetch_proxy else " (直连优先模式)"
            log_buffer.write(f"[*] 开始抓取 {len(active_urls)} 个活动订阅源{proxy_hint}...")

            def _on_source_result(src_url, success, count, err_msg="", via=""):
                if success:
                    status_txt = f"解析到 {count} 个代理节点" if count > 0 else "成功连接 (0个节点)"
                    config_mgr.record_source_fetch_result(src_url, True, count, status_txt)
                else:
                    status_txt = f"失败: {err_msg[:45]}"
                    config_mgr.record_source_fetch_result(src_url, False, 0, status_txt)

                via_tag = f"[{via}] " if via else ""
                log_buffer.write(f"    {'[✓]' if success else '[✗]'} {via_tag}{src_url} → {status_txt}")

            raw_nodes, source_nodes_map = mv.fetch_raw_nodes(on_result_cb=_on_source_result, front_proxy=fetch_proxy, return_sources=True)
            log_buffer.write(f"[+] 初始抓取去重前总数: {len(raw_nodes)}")

            # 4. 解析协议
            self.current_stage = "parsing"
            candidates = []
            parse_fail = 0
            for uri in raw_nodes:
                p = mv.parse_node_uri(uri)
                if not p:
                    parse_fail += 1
                    continue
                outbound, server, port, proto = p
                if mv.BLACKLIST_NAME_HINTS.search(uri):
                    continue
                candidates.append((uri, outbound, server, port, proto))

            log_buffer.write(f"[+] 协议解析成功: {len(candidates)} 个候选节点 (失败 {parse_fail})")

            # 5. Cloudflare 优选 IP 智能注入
            if cfg.get("cf_clean_ip", {}).get("enabled", True):
                self.current_stage = "optimizing_cf"
                log_buffer.write("[*] 正在执行 Cloudflare Clean IP 优选与注入...")
                candidates = cf_optimizer.optimize_candidates(candidates)

            # 6. 测前凭据去重
            seen_keys, deduped = {}, []
            for item in candidates:
                uri, outbound, server, port, proto = item
                sni = str(outbound.get("tls", {}).get("server_name") or "") if isinstance(outbound, dict) else ""
                path = str(outbound.get("transport", {}).get("path") or "") if isinstance(outbound, dict) else ""
                cred = str(outbound.get("uuid") or outbound.get("password") or "") if isinstance(outbound, dict) else ""
                key = (server.lower() if server else "", port, proto, cred, sni.lower(), path)
                if key not in seen_keys:
                    seen_keys[key] = [uri]
                    deduped.append(item)
                else:
                    seen_keys[key].append(uri)
            log_buffer.write(f"[*] 测前指纹去重: {len(candidates)} → {len(deduped)}")
            candidates = deduped

            # 7. 端口预检
            self.current_stage = "prefiltering"
            log_buffer.write("[*] 正在进行端口预检...")
            candidates = mv.prefilter_candidates(candidates)

            # 8. 真实测活 (分批呼吸冷却机制，彻底杜绝海量节点高并发导致端口耗尽与运营商限流)
            self.current_stage = "probing"
            total_cand = len(candidates)
            max_workers = cfg.get("network", {}).get("max_workers", 16)
            batch_size = 150  # 每批 150 个节点，批次间休眠 1.5s 彻底释放 TIME_WAIT 与系统句柄
            total_batches = (total_cand + batch_size - 1) // batch_size if total_cand else 1
            log_buffer.write(f"[*] 启动 sing-box 多进程真实测活: 总量 {total_cand} 个，并发 {max_workers}，分 {total_batches} 批执行...")
            self.progress = {"current": 0, "total": total_cand, "percentage": 0}

            # 包装带进度的单节点测试与失败原因诊断
            test_results = []
            failed_nodes_detail = []
            done_cnt = 0
            fail_stats = {}

            for b_idx in range(total_batches):
                chunk = candidates[b_idx * batch_size : (b_idx + 1) * batch_size]
                if not chunk:
                    continue

                with mv.ThreadPoolExecutor(max_workers=max_workers) as ex:
                    futs = {ex.submit(mv.test_single_node, item, True, True): item for item in chunk}
                    for f in mv.as_completed(futs):
                        done_cnt += 1
                        item = futs[f]
                        try:
                            res, reason = f.result()
                        except Exception as e:
                            res, reason = None, f"err_{e}"
                        if res:
                            test_results.append(res)
                        else:
                            fail_stats[reason] = fail_stats.get(reason, 0) + 1
                            srv = item[2]
                            port = item[3]
                            proto = item[4]
                            ps = item[1].get("ps", "") if isinstance(item[1], dict) else ""
                            failed_nodes_detail.append({"server": srv, "port": port, "proto": proto, "ps": ps, "reason": reason})

                        pct = int(done_cnt / total_cand * 100) if total_cand else 100
                        self.progress = {"current": done_cnt, "total": total_cand, "percentage": pct}
                        if done_cnt % 20 == 0 or done_cnt == total_cand:
                            log_buffer.write(f"[*] 测活进度: {done_cnt}/{total_cand} ({pct}%), 存活: {len(test_results)}")

                # 批次间呼吸冷却：主动垃圾回收并让操作系统释放 TIME_WAIT 套接字
                if b_idx < total_batches - 1:
                    import gc
                    gc.collect()
                    time.sleep(1.5)

            # 淘汰原因分类汇总与逐点诊断日志 (严格三道铁律判定)
            conn_fails = {k: v for k, v in fail_stats.items() if not k.startswith("latency_exceeded") and not k.startswith("speed_low")}
            lat_fails = {k: v for k, v in fail_stats.items() if k.startswith("latency_exceeded")}
            spd_fails = {k: v for k, v in fail_stats.items() if k.startswith("speed_low")}

            fail_conn_cnt = sum(conn_fails.values())
            fail_lat_cnt = sum(lat_fails.values())
            fail_spd_cnt = sum(spd_fails.values())

            if fail_stats:
                log_buffer.write(f"[📊] 测活硬淘汰统计 (共淘汰 {len(failed_nodes_detail)} 个节点):")
                if conn_fails:
                    log_buffer.write(f"    【1. 无法建立连接淘汰: {fail_conn_cnt} 个】")
                    for r_name, r_cnt in sorted(conn_fails.items(), key=lambda x: x[1], reverse=True):
                        log_buffer.write(f"        - {r_name}: {r_cnt} 个")
                if lat_fails:
                    log_buffer.write(f"    【2. 延迟超标淘汰 (>2000ms): {fail_lat_cnt} 个】")
                    for r_name, r_cnt in sorted(lat_fails.items(), key=lambda x: x[1], reverse=True):
                        log_buffer.write(f"        - {r_name}: {r_cnt} 个")
                if spd_fails:
                    log_buffer.write(f"    【3. 网速过慢淘汰 (<1MB/s): {fail_spd_cnt} 个】")
                    for r_name, r_cnt in sorted(spd_fails.items(), key=lambda x: x[1], reverse=True):
                        log_buffer.write(f"        - {r_name}: {r_cnt} 个")

            if failed_nodes_detail:
                log_buffer.write(f"[*] 淘汰节点明细清单 (共 {len(failed_nodes_detail)} 个):")
                for f_item in failed_nodes_detail[:50]:
                    ps_str = f" [{f_item['ps']}]" if f_item['ps'] else ""
                    log_buffer.write(f"    [✗ 淘汰] {f_item['proto'].upper()} {f_item['server']}:{f_item['port']}{ps_str} → 原因: {f_item['reason']}")
                if len(failed_nodes_detail) > 50:
                    log_buffer.write(f"    ... (其余 {len(failed_nodes_detail) - 50} 个淘汰节点原因同上，已归入上述三类统计)")

            log_buffer.write(f"[+] 测活完成! 共筛选出 {len(test_results)} 个连通/低延迟/高速优质存活节点")

            # 9. 分类与多格式导出
            self.current_stage = "exporting"
            log_buffer.write("[*] 分析出口 IP 情报并导出多格式订阅...")
            unique_nodes, residential, non_residential = mv.classify_and_export(test_results)

            fail_dup_cnt = len(test_results) - len(unique_nodes)
            high_quality_cnt = len(unique_nodes)

            log_buffer.write("================ 测活核心统计报告 ================")
            log_buffer.write(f"测活节点共：{total_cand}个")
            log_buffer.write(f"延迟超2000ms淘汰：{fail_lat_cnt}个")
            log_buffer.write(f"节点无法建立连接淘汰：{fail_conn_cnt}个")
            log_buffer.write(f"下载速度小于1m淘汰：{fail_spd_cnt}个")
            log_buffer.write(f"重复节点检测淘汰：{fail_dup_cnt}个")
            log_buffer.write(f"推荐使用高质量节点：{high_quality_cnt}个")
            log_buffer.write("==================================================")

            total_out, res_out = mv.export_all(unique_nodes, residential, non_residential)
            mv.update_readme(total_out, res_out)

            # 计算各订阅源的实测节点存活率 (供订阅源管理标记劣质源)
            try:
                survived_uris = {res["raw"] for res in test_results if isinstance(res, dict) and "raw" in res}
                source_stats = {}
                for src_url, nodes_in_src in source_nodes_map.items():
                    s_url = src_url.strip().rstrip("/")
                    total_s = len(nodes_in_src)
                    alive_s = len(survived_uris & set(nodes_in_src))
                    rate_s = round((alive_s / total_s) * 100, 1) if total_s > 0 else 0.0
                    source_stats[s_url] = {"total": total_s, "alive": alive_s, "rate": rate_s}
                config_mgr.record_source_survival_rate(source_stats)
            except Exception as e:
                log_buffer.write(f"[!] 记录订阅源存活率异常: {e}")

            duration = int(time.time() - t0)
            now_iso = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")

            # 更新配置持久化状态
            config_mgr.save_config({
                "scheduler": {
                    "last_run": now_iso,
                    "last_duration_s": duration,
                    "last_status": "成功",
                    "last_node_count": total_out,
                    "last_residential_count": res_out
                }
            })

            # 自动同步至 GitHub (若启用)
            gh_cfg = cfg.get("github_sync", {})
            if gh_cfg.get("enabled") and gh_cfg.get("token") and gh_cfg.get("repo"):
                log_buffer.write("[*] 检测到 GitHub 云端同步已开启，正在向 GitHub 推送订阅并刷新 CDN 缓存...")
                try:
                    try:
                        import web.github_sync as github_sync
                    except ImportError:
                        import github_sync
                    sync_res = github_sync.sync_files_to_github(
                        token=gh_cfg.get("token", ""),
                        repo=gh_cfg.get("repo", ""),
                        branch=gh_cfg.get("branch", "main"),
                        target_dir=gh_cfg.get("target_dir", "output"),
                        local_dir=config_mgr.get_output_dir(),
                        log_cb=log_buffer.write,
                        trigger="auto"
                    )
                    cdn_links = github_sync.generate_cdn_links(
                        repo=gh_cfg.get("repo", ""),
                        branch=gh_cfg.get("branch", "main"),
                        target_dir=gh_cfg.get("target_dir", "output")
                    )
                    config_mgr.save_config({
                        "github_sync": {
                            "last_sync_time": now_iso,
                            "last_sync_status": sync_res.get("message", "已同步"),
                            "cdn_links": cdn_links
                        }
                    })
                except Exception as sync_err:
                    log_buffer.write(f"    [!] GitHub 自动同步异常: {sync_err}")
                    config_mgr.save_config({
                        "github_sync": {
                            "last_sync_time": now_iso,
                            "last_sync_status": f"同步失败: {str(sync_err)[:40]}"
                        }
                    })

            log_buffer.write(f"🎉 === 测活完成! 耗时: {duration}s, 存活总数: {total_out}, 住宅IP: {res_out} ===")

        except Exception as e:
            err_trace = traceback.format_exc()
            log_buffer.write(f"❌ [错误] 测活流水线异常中断: {e}\n{err_trace}")
            config_mgr.save_config({
                "scheduler": {
                    "last_run": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "last_status": f"失败: {str(e)[:50]}"
                }
            })
        finally:
            try:
                sys.stdout.flush()
                sys.stdout = old_stdout
            except Exception:
                pass
            with self._lock:
                self.is_running = False
                self.current_stage = "idle"


engine_runner = EngineRunner()
