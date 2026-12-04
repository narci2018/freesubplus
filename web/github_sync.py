# -*- coding: utf-8 -*-
"""
GitHub 自动同步与 jsDelivr CDN 加速模块
========================================
- 使用 GitHub REST API 将本地测活产物文件自动推送到用户指定的 GitHub 仓库
- 自动生成 GitHub Raw 与 jsDelivr 免费 CDN 加速订阅链接
- 每次推送后自动请求 purge.jsdelivr.net 刷新 CDN 边缘节点缓存
"""

import os
import json
import time
import base64
import requests
from pathlib import Path
from datetime import datetime, timezone


def get_headers(token: str) -> dict:
    headers = {
        "Accept": "application/vnd.github.v3+json",
        "User-Agent": "FreeSub-WebUI/2.0"
    }
    if token:
        clean_token = token.strip()
        headers["Authorization"] = f"Bearer {clean_token}"
    return headers


def test_github_connection(token: str, repo: str) -> dict:
    """测试 GitHub Token 和 Repo 的连通性与读写权限"""
    token = token.strip()
    repo = repo.strip().strip("/")
    if not token:
        return {"status": "error", "message": "GitHub Token 不能为空"}
    if not repo or "/" not in repo:
        return {"status": "error", "message": "仓库格式必须为 '用户名/仓库名'，如 'myname/freesub-sub'"}

    url = f"https://api.github.com/repos/{repo}"
    try:
        r = requests.get(url, headers=get_headers(token), timeout=15)
        if r.status_code == 200:
            data = r.json()
            permissions = data.get("permissions", {})
            can_push = permissions.get("push", False) or permissions.get("admin", False)
            default_branch = data.get("default_branch", "main")
            return {
                "status": "ok",
                "message": f"连接成功！仓库: {data.get('full_name')} (公开/私有: {'私有' if data.get('private') else '公开'})",
                "can_push": can_push,
                "default_branch": default_branch,
                "stars": data.get("stargazers_count", 0)
            }
        elif r.status_code == 401:
            return {"status": "error", "message": "GitHub Token 无效或已过期 (401 Unauthorized)"}
        elif r.status_code == 404:
            return {"status": "error", "message": f"未找到仓库 '{repo}'，请确认仓库已在 GitHub 创建且 Token 具有访问权限 (404 Not Found)"}
        else:
            return {"status": "error", "message": f"GitHub API 响应异常: HTTP {r.status_code} - {r.text[:100]}"}
    except Exception as e:
        return {"status": "error", "message": f"网络连接异常: {str(e)}"}


def generate_cdn_links(repo: str, branch: str = "main", target_dir: str = "output") -> dict:
    """根据 repo、branch 和产物路径生成 GitHub Raw 和 jsdelivr CDN 加速链接"""
    repo = repo.strip().strip("/")
    branch = branch.strip() or "main"
    path_prefix = target_dir.strip("/").strip()
    if path_prefix:
        path_prefix = f"{path_prefix}/"
    else:
        path_prefix = ""

    if not repo:
        return {}

    files = {
        "clash": f"{path_prefix}clash.yaml",
        "v2ray": f"{path_prefix}v2ray.txt",
        "singbox": f"{path_prefix}singbox.json",
        "residential_clash": f"{path_prefix}residential-clash.yaml",
        "residential_v2ray": f"{path_prefix}residential.txt",
        "residential_singbox": f"{path_prefix}residential-singbox.json",
        "residential_nodes": f"{path_prefix}residential_nodes.json"
    }

    links = {}
    for key, fpath in files.items():
        links[key] = {
            "github_raw": f"https://raw.githubusercontent.com/{repo}/{branch}/{fpath}",
            "jsdelivr_cdn": f"https://cdn.jsdelivr.net/gh/{repo}@{branch}/{fpath}",
            "ghproxy_cdn": f"https://ghfast.top/https://raw.githubusercontent.com/{repo}/{branch}/{fpath}",
            "filename": os.path.basename(fpath)
        }
    return links


def get_proxy():
    try:
        from web.config_mgr import config_mgr
        front_proxy = config_mgr.get_config().get("network", {}).get("front_proxy", "").strip()
        if front_proxy:
            p_url = front_proxy
            if p_url.startswith("socks5://"):
                p_url = "socks5h://" + p_url[len("socks5://"):]
            elif p_url.startswith("socks4://"):
                p_url = "socks4a://" + p_url[len("socks4://"):]
            return {"http": p_url, "https": p_url}
    except Exception:
        pass
    return None


def purge_jsdelivr_cache(repo: str, branch: str, file_path: str) -> bool:
    """向 purge.jsdelivr.net 发送缓存刷新请求"""
    repo = repo.strip().strip("/")
    branch = branch.strip() or "main"
    url = f"https://purge.jsdelivr.net/gh/{repo}@{branch}/{file_path}"
    try:
        r = requests.get(url, timeout=10, proxies=get_proxy())
        return r.status_code == 200
    except Exception:
        return False


CORE_TARGET_FILENAMES = [
    "clash.yaml",
    "v2ray.txt",
    "singbox.json",
    "residential_nodes.json"
]


def count_output_nodes(output_dir: Path) -> dict:
    """
    统计 output 目录下四个核心产物文件的节点数量
    """
    counts = {
        "clash": 0,
        "v2ray": 0,
        "singbox": 0,
        "residential": 0,
        "general": 0,
        "total": 0,
        "summary": "0 节点"
    }
    output_dir = Path(output_dir)

    # 1. residential_nodes.json
    res_file = output_dir / "residential_nodes.json"
    if res_file.exists():
        try:
            with open(res_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                counts["residential"] = len(data.get("nodes", []))
        except Exception:
            pass

    # 2. clash.yaml
    clash_file = output_dir / "clash.yaml"
    if clash_file.exists():
        try:
            with open(clash_file, "r", encoding="utf-8") as f:
                counts["clash"] = sum(1 for line in f if line.strip().startswith("- name:"))
        except Exception:
            pass

    # 3. v2ray.txt
    v2ray_file = output_dir / "v2ray.txt"
    if v2ray_file.exists():
        try:
            txt = v2ray_file.read_text(encoding="utf-8").strip()
            try:
                b = base64.b64decode(txt).decode("utf-8", errors="ignore")
                lines = [l for l in b.splitlines() if l.strip()]
                counts["v2ray"] = len(lines)
            except Exception:
                counts["v2ray"] = len([l for l in txt.splitlines() if l.strip()])
        except Exception:
            pass

    # 4. singbox.json
    singbox_file = output_dir / "singbox.json"
    if singbox_file.exists():
        try:
            with open(singbox_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                outbounds = data.get("outbounds", [])
                counts["singbox"] = len([o for o in outbounds if o.get("type") not in ("direct", "block", "dns")])
        except Exception:
            pass

    # 通用订阅节点数取 clash / v2ray / singbox 最大者 (三者为同源多格式导出)
    general_cnt = max(counts["clash"], counts["v2ray"], counts["singbox"])
    counts["general"] = general_cnt
    counts["total"] = general_cnt + counts["residential"]
    counts["summary"] = f"总计 {counts['total']} 个 (通用: {general_cnt}, 住宅: {counts['residential']})"
    return counts


def get_history_file() -> Path:
    try:
        from web.config_mgr import DATA_DIR
        return DATA_DIR / "github_sync_history.json"
    except Exception:
        return Path("data") / "github_sync_history.json"


def load_sync_history(limit: int = 50) -> list:
    """读取历史同步记录"""
    hfile = get_history_file()
    if hfile.exists():
        try:
            with open(hfile, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    return data[:limit]
        except Exception:
            pass
    return []


def add_sync_history_record(record: dict, max_records: int = 100) -> list:
    """新增一条历史同步记录"""
    hfile = get_history_file()
    history = []
    if hfile.exists():
        try:
            with open(hfile, "r", encoding="utf-8") as f:
                history = json.load(f)
                if not isinstance(history, list):
                    history = []
        except Exception:
            history = []

    history.insert(0, record)
    history = history[:max_records]

    try:
        hfile.parent.mkdir(parents=True, exist_ok=True)
        with open(hfile, "w", encoding="utf-8") as f:
            json.dump(history, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[GitHubSync] 保存同步历史异常: {e}")
    return history


def clear_sync_history() -> bool:
    """清空历史同步记录"""
    hfile = get_history_file()
    try:
        if hfile.exists():
            with open(hfile, "w", encoding="utf-8") as f:
                json.dump([], f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False


def sync_files_to_github(token: str, repo: str, branch: str, target_dir: str, local_dir: Path, log_cb=None, trigger: str = "manual") -> dict:
    """
    将本地输出目录中的 4 个核心产物文件批量上传至 GitHub 仓库，并刷新 jsdelivr 缓存，同时记录历史。
    4 个核心文件：
      1. clash.yaml
      2. v2ray.txt
      3. singbox.json
      4. residential_nodes.json
    """
    token = token.strip()
    repo = repo.strip().strip("/")
    branch = branch.strip() or "main"
    path_prefix = target_dir.strip("/").strip()
    if path_prefix:
        path_prefix = f"{path_prefix}/"
    else:
        path_prefix = ""

    if not token or not repo:
        return {"status": "error", "message": "GitHub Token 或仓库名称未配置"}

    def log(msg):
        safe_msg = str(msg)
        if log_cb:
            try:
                log_cb(safe_msg)
            except UnicodeEncodeError:
                log_cb(safe_msg.encode("ascii", errors="replace").decode("ascii"))
        else:
            try:
                print(f"[GitHubSync] {safe_msg}")
            except UnicodeEncodeError:
                print(f"[GitHubSync] {safe_msg.encode('ascii', errors='replace').decode('ascii')}")

    # 统计更新节点数量
    node_counts = count_output_nodes(local_dir)
    log(f"[*] 开始向 GitHub 同步产物: {repo} (分支: {branch})...")
    log(f"[*] 当前待推送产物节点统计: {node_counts['summary']}")
    headers = get_headers(token)
    proxies = get_proxy()

    # 严格对齐用户界面中展示的 4 个全球加速订阅直链文件
    target_filenames = list(CORE_TARGET_FILENAMES)

    synced_files = []
    failed_files = []

    for fname in target_filenames:
        local_file = local_dir / fname
        if not local_file.exists():
            continue

        remote_path = f"{path_prefix}{fname}"
        file_api_url = f"https://api.github.com/repos/{repo}/contents/{remote_path}"

        uploaded = False
        for attempt in range(1, 4):
            try:
                with open(local_file, "rb") as f:
                    content_bytes = f.read()
                b64_content = base64.b64encode(content_bytes).decode("utf-8")

                # 1. 检查远端是否已存在该文件 (获取其 sha 以便覆盖更新)
                sha = None
                get_res = requests.get(f"{file_api_url}?ref={branch}", headers=headers, proxies=proxies, timeout=20)
                if get_res.status_code == 200:
                    sha = get_res.json().get("sha")

                # 2. 提交 PUT 请求完全覆盖远端文件
                commit_payload = {
                    "message": f"Auto update subscriptions [{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}]",
                    "content": b64_content,
                    "branch": branch
                }
                if sha:
                    commit_payload["sha"] = sha

                put_res = requests.put(file_api_url, headers=headers, proxies=proxies, json=commit_payload, timeout=60)
                if put_res.status_code in (200, 201):
                    synced_files.append(fname)
                    uploaded = True
                    log(f"    [OK] 已推送 {remote_path} 至 GitHub")
                    # 3. 刷新 jsDelivr 缓存
                    purge_ok = purge_jsdelivr_cache(repo, branch, remote_path)
                    if purge_ok:
                        log(f"    [CDN] 已刷新 jsDelivr CDN 边缘节点缓存: {fname}")
                    break
                else:
                    err_text = put_res.text[:100]
                    if attempt == 3:
                        failed_files.append(f"{fname} (HTTP {put_res.status_code})")
                        log(f"    [FAIL] 推送 {fname} 失败: HTTP {put_res.status_code} - {err_text}")
            except Exception as e:
                if attempt == 3:
                    failed_files.append(f"{fname} ({str(e)[:40]})")
                    log(f"    [FAIL] 上传 {fname} 异常: {str(e)[:50]}")
            time.sleep(2)

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    if synced_files:
        msg = f"GitHub 同步完成: 成功推送 {len(synced_files)} 个核心文件，包含节点 {node_counts['total']} 个 (通用: {node_counts['general']}, 住宅: {node_counts['residential']})"
        if failed_files:
            msg += f"，失败 {len(failed_files)} 个"
        log(f"[+] {msg}")
        status = "ok"
    else:
        msg = f"未成功同步任何文件: {', '.join(failed_files)}"
        log(f"[!] {msg}")
        status = "error"

    # 持久化记录到更新历史记录
    history_record = {
        "id": f"sync_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{os.urandom(3).hex()}",
        "time": now_str,
        "trigger": trigger,
        "status": "success" if synced_files else "failed",
        "node_counts": node_counts,
        "files_synced": synced_files,
        "files_failed": failed_files,
        "message": msg,
        "repo": repo,
        "branch": branch
    }
    add_sync_history_record(history_record)

    return {
        "status": status,
        "synced": synced_files,
        "failed": failed_files,
        "message": msg,
        "node_counts": node_counts,
        "history_record": history_record
    }
