import sys
import json
import asyncio
import ipaddress
import random
import os
import time
import signal

PROGRESS_FILE = "scan_progress.json"
TASK_FILE = "scan_task.json"
IPS_FILE = "scan_ips.txt"
RESULTS_FILE = "local_custom_pool.txt"

async def check_ip(ip: str, port: int, sem: asyncio.Semaphore):
    async with sem:
        writer = None
        try:
            start_time = time.time()
            reader, writer = await asyncio.wait_for(asyncio.open_connection(ip, port), timeout=1.5)
            latency = (time.time() - start_time) * 1000
            return True, ip, port, latency
        except Exception:
            return False, ip, port, 0
        finally:
            if writer is not None:
                try:
                    writer.close()
                    await asyncio.wait_for(writer.wait_closed(), timeout=0.5)
                except Exception:
                    pass

async def main():
    is_resume = "--resume" in sys.argv
    is_throttled = "--throttle" in sys.argv

    country = "ALL"
    ports = [443, 8443, 2053, 2083, 2087, 2096]
    country_name = "全部国家"
    scanned_count = 0
    start_ip_index = 0
    current_ip_index = 0
    resume_count = 0
    all_ips = []

    # 1. 断点恢复模式或新任务模式
    if is_resume or (len(sys.argv) == 1 and os.path.exists(TASK_FILE)):
        if not os.path.exists(TASK_FILE):
            print(f"[Scanner Error] 未找到断点任务文件 {TASK_FILE}，无法恢复。")
            return

        try:
            with open(TASK_FILE, "r", encoding="utf-8") as f:
                task_data = json.load(f)
            country = task_data.get("country", "ALL")
            ports = [int(p) for p in task_data.get("ports", [443, 8443, 2053, 2083, 2087, 2096])]
            country_name = task_data.get("country_name", country.upper())
            scanned_count = int(task_data.get("scanned_tasks", 0))
            start_ip_index = int(task_data.get("scanned_ip_index", 0))
            current_ip_index = start_ip_index
            resume_count = int(task_data.get("resume_count", 0)) + 1
            print(f"[Scanner] 触发断点恢复 (第 {resume_count} 次恢复): 国家={country}, 已扫描任务={scanned_count}, 起始IP索引={start_ip_index}")
        except Exception as e:
            print(f"[Scanner Error] 读取断点数据失败: {e}")
            return

        # 加载待测 IP 列表
        if os.path.exists(IPS_FILE):
            with open(IPS_FILE, "r", encoding="utf-8") as f:
                all_ips = [line.strip() for line in f if line.strip()]
        else:
            # 若 IPS_FILE 意外丢失，尝试从 temp_scan_req.json 重新构建
            if os.path.exists("temp_scan_req.json"):
                with open("temp_scan_req.json", "r", encoding="utf-8") as f:
                    cidrs = json.load(f).get("cidrs", [])
                for cidr in cidrs:
                    try:
                        net = ipaddress.ip_network(cidr, strict=False)
                        for ip in net:
                            all_ips.append(str(ip))
                            if len(all_ips) > 500000:
                                break
                    except Exception:
                        pass
                random.shuffle(all_ips)
                if len(all_ips) > 100000:
                    all_ips = all_ips[:100000]
                with open(IPS_FILE, "w", encoding="utf-8") as f:
                    f.write("\n".join(all_ips))
    else:
        if len(sys.argv) < 3:
            print("Usage: scanner.py <country> <ports_csv> [<country_name>] [--throttle] or scanner.py --resume")
            return

        country = sys.argv[1]
        ports = [int(p) for p in sys.argv[2].split(",")]
        country_name = sys.argv[3] if len(sys.argv) > 3 and not sys.argv[3].startswith("--") else country.upper()

        cidrs = []
        if os.path.exists("temp_scan_req.json"):
            with open("temp_scan_req.json", "r", encoding="utf-8") as f:
                req = json.load(f)
                cidrs = req.get("cidrs", [])

        print(f"Expanding {len(cidrs)} CIDRs for country {country}...")
        for cidr in cidrs:
            try:
                net = ipaddress.ip_network(cidr, strict=False)
                for ip in net:
                    all_ips.append(str(ip))
                    if len(all_ips) > 500000:
                        break
            except Exception:
                pass

        random.shuffle(all_ips)
        if len(all_ips) > 100000:
            all_ips = all_ips[:100000]

        # 保存本次任务规划的完整 IP 列表，供断点恢复使用
        with open(IPS_FILE, "w", encoding="utf-8") as f:
            f.write("\n".join(all_ips))

        # 新任务启动，清空旧结果
        with open(RESULTS_FILE, "w", encoding="utf-8") as f:
            f.write("")

    total_tasks = len(all_ips) * len(ports)
    print(f"[Scanner] 任务总量: {len(all_ips)} 个IP x {len(ports)} 个端口 = {total_tasks} 个扫描项. 当前起点: IP索引 {start_ip_index}")

    def write_state(scanned_tasks, total_t, ip_idx, is_running, status="running"):
        now = time.time()
        pid = os.getpid()
        prog = {
            "scanned": scanned_tasks,
            "total": total_t,
            "is_running": is_running,
            "status": status,
            "pid": pid,
            "last_heartbeat": now,
            "resumed": resume_count > 0,
            "resume_count": resume_count,
            "country": country,
            "country_name": country_name
        }
        try:
            with open(PROGRESS_FILE, "w", encoding="utf-8") as f:
                json.dump(prog, f)
        except Exception:
            pass

        task = {
            "country": country,
            "ports": ports,
            "country_name": country_name,
            "total_tasks": total_t,
            "scanned_tasks": scanned_tasks,
            "scanned_ip_index": ip_idx,
            "is_running": is_running,
            "status": status,
            "pid": pid,
            "last_heartbeat": now,
            "auto_recover": is_running,
            "resume_count": resume_count
        }
        try:
            with open(TASK_FILE, "w", encoding="utf-8") as f:
                json.dump(task, f, indent=2)
        except Exception:
            pass

    write_state(scanned_count, total_tasks, start_ip_index, True, "running")

    sem = asyncio.Semaphore(200)
    found_ips = []
    new_found_ips = []
    is_running = True

    # 信号拦截（容器重启/终止时优雅记录断点）
    def handle_exit_signal(sig, frame):
        nonlocal is_running
        print(f"[Scanner] 捕获终止信号 ({sig})，立即保存断点状态...")
        is_running = False
        write_state(scanned_count, total_tasks, current_ip_index, False, "interrupted")
        if new_found_ips:
            try:
                with open(RESULTS_FILE, "a", encoding="utf-8") as f:
                    for res in new_found_ips:
                        f.write(res + "\n")
            except Exception:
                pass
        sys.exit(0)

    try:
        signal.signal(signal.SIGTERM, handle_exit_signal)
        signal.signal(signal.SIGINT, handle_exit_signal)
    except Exception:
        pass

    async def progress_monitor():
        while is_running:
            try:
                write_state(scanned_count, total_tasks, current_ip_index, True, "running")
            except Exception:
                pass

            if new_found_ips:
                try:
                    with open(RESULTS_FILE, "a", encoding="utf-8") as f:
                        for res in new_found_ips:
                            f.write(res + "\n")
                    new_found_ips.clear()
                except Exception:
                    pass
            await asyncio.sleep(2)

    monitor_task = asyncio.create_task(progress_monitor())

    async def worker(ip, port):
        nonlocal scanned_count
        success, ip_str, p, latency = await check_ip(ip, port, sem)
        scanned_count += 1

        if success:
            result_str = f"{ip_str}:{p}#[{country.upper()} {country_name} {latency:.2f}ms]"
            found_ips.append(result_str)
            new_found_ips.append(result_str)

    chunk_size = 500 if is_throttled else 5000

    for i in range(start_ip_index, len(all_ips), chunk_size):
        if not is_running:
            break
        chunk_ips = all_ips[i:i+chunk_size]
        tasks = []
        for ip in chunk_ips:
            for port in ports:
                tasks.append(asyncio.create_task(worker(ip, port)))
        await asyncio.gather(*tasks)
        current_ip_index = i + len(chunk_ips)
        write_state(scanned_count, total_tasks, current_ip_index, True, "running")

        if is_throttled:
            await asyncio.sleep(1.5)

    is_running = False
    await monitor_task

    # 最终收尾
    final_status = "completed" if current_ip_index >= len(all_ips) else "interrupted"
    write_state(scanned_count, total_tasks, current_ip_index, False, final_status)
    if new_found_ips:
        with open(RESULTS_FILE, "a", encoding="utf-8") as f:
            for res in new_found_ips:
                f.write(res + "\n")

if __name__ == "__main__":
    asyncio.run(main())
