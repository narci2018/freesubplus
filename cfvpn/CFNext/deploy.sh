#!/usr/bin/env bash
# ==============================================================================
# CFNext 一键自动化部署脚本 (支持浏览器 OAuth 授权、自动创建 KV 与发布)
# ==============================================================================

set -e

GREEN='\033[0;32m'
CYAN='\033[0;36m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

echo -e "${CYAN}======================================================${NC}"
echo -e "${CYAN}        CFNext 自动化部署助手 (Cloudflare)          ${NC}"
echo -e "${CYAN}======================================================${NC}"

# 1. 检测 Node.js 与 npm / npx 环境
if ! command -v node >/dev/null 2>&1 || ! command -v npx >/dev/null 2>&1; then
    echo -e "${RED}[错误] 未检测到 Node.js 或 npx 环境！${NC}"
    echo -e "${YELLOW}请先安装 Node.js (推荐 LTS 版本: https://nodejs.org/)${NC}"
    exit 1
fi

NODE_VER=$(node -v)
echo -e "${GREEN}[✔] Node.js 环境正常 (${NODE_VER})${NC}"

# 2. 检查 Cloudflare 登录授权状态 (OAuth 浏览器登录)
echo -e "\n${YELLOW}[1/5] 正在检查 Cloudflare 授权凭据...${NC}"
LOGIN_STATUS=0
npx wrangler whoami >/dev/null 2>&1 || LOGIN_STATUS=$?

if [ $LOGIN_STATUS -ne 0 ]; then
    echo -e "${YELLOW}未检测到有效登录信息，即将唤起默认浏览器进行 Cloudflare OAuth 授权...${NC}"
    echo -e "${CYAN}提示：浏览器中将打开 Cloudflare 授权页面，请点击【Allow / 允许】${NC}"
    npx wrangler login
    if ! npx wrangler whoami >/dev/null 2>&1; then
        echo -e "${RED}[错误] Cloudflare 授权失败或已取消，请重新运行脚本。${NC}"
        exit 1
    fi
fi

echo -e "${GREEN}[✔] Cloudflare OAuth 授权有效！${NC}"
npx wrangler whoami | grep -E "Account Name|Account ID" || true

# 3. 收集并生成配置信息
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

DEFAULT_NAME="cfnext-app"
echo -e "\n${YELLOW}[2/5] 配置部署参数${NC}"
read -r -p "请输入 Cloudflare Worker 项目名称 [默认: ${DEFAULT_NAME}]: " INPUT_NAME
PROJECT_NAME="${INPUT_NAME:-$DEFAULT_NAME}"
PROJECT_NAME=$(echo "$PROJECT_NAME" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9-')

# 自动生成或输入 UUID
AUTO_UUID=$(node -e "console.log(require('crypto').randomUUID())")
read -r -p "请输入节点 UUID [默认自动生成: ${AUTO_UUID}]: " INPUT_UUID
UUID="${INPUT_UUID:-$AUTO_UUID}"

read -r -p "请输入自定义访问路径 (可留空，默认以 UUID 访问): " INPUT_PATH
CUSTOM_PATH=$(echo "$INPUT_PATH" | sed 's/^\///')

read -r -p "请输入后台管理员密码 (可选，若设置则访问面板需登录): " INPUT_ADMIN
ADMIN_PASS="${INPUT_ADMIN}"

# 4. 自动创建或获取 KV 命名空间
echo -e "\n${YELLOW}[3/5] 准备 Cloudflare KV 存储空间...${NC}"
KV_TITLE="${PROJECT_NAME}_KV"

KV_SCRIPT=$(cat << 'NODE_EOF'
const { execSync } = require('child_process');
const title = process.argv[1];
function findId() {
  try {
    const raw = execSync('npx wrangler kv namespace list', { encoding: 'utf8' });
    const m = raw.match(/\[[\s\S]*\]/);
    if (m) {
      const list = JSON.parse(m[0]);
      const found = list.find(x => x.title === title || x.title === `${title}_K` || x.title === `${title}_C` || x.title === `${title}_KV`);
      if (found && found.id) return found.id;
    }
  } catch (e) {}
  return null;
}

let id = findId();
if (id) {
  console.log(id);
  process.exit(0);
}

try {
  const out = execSync(`npx wrangler kv namespace create "${title}"`, { encoding: 'utf8' });
  const m = out.match(/id\s*=\s*["']([a-f0-9]{32}|[^"']+)["']/);
  if (m && m[1]) {
    console.log(m[1]);
    process.exit(0);
  }
} catch (e) {
  id = findId();
  if (id) {
    console.log(id);
    process.exit(0);
  }
}
NODE_EOF
)

KV_ID=$(node -e "$KV_SCRIPT" "$KV_TITLE" 2>/dev/null || true)

if [ -z "$KV_ID" ]; then
    echo -e "${YELLOW}未能自动解析 KV ID，正在尝试直接创建...${NC}"
    npx wrangler kv namespace create "$KV_TITLE" || true
    echo -e "${YELLOW}请粘贴上方输出中的 KV id (例如: c554b7...): ${NC}"
    read -r KV_ID
fi

if [ -z "$KV_ID" ]; then
    echo -e "${RED}[错误] 缺少 KV 命名空间 ID，无法继续部署。${NC}"
    exit 1
fi

echo -e "${GREEN}[✔] 绑定 KV 命名空间成功: ${KV_TITLE} (ID: ${KV_ID})${NC}"

# 5. 生成部署源文件 _worker.js 与 wrangler.toml
echo -e "\n${YELLOW}[4/5] 正在生成部署文件与配置文件...${NC}"

if [ -f "CFNext 明文版.js" ]; then
    cp -f "CFNext 明文版.js" "_worker.js"
elif [ -f "CFNext 混淆版.js" ]; then
    cp -f "CFNext 混淆版.js" "_worker.js"
else
    echo -e "${RED}[错误] 未在当前目录下找到 CFNext 源码文件！${NC}"
    exit 1
fi

cat <<EOF > wrangler.toml
name = "${PROJECT_NAME}"
main = "_worker.js"
compatibility_date = "2026-01-20"
keep_vars = true

[[kv_namespaces]]
binding = "K"
id = "${KV_ID}"

[vars]
U = "${UUID}"\nD = "${CUSTOM_PATH}"\nADMIN = "${ADMIN_PASS}"
EOF

echo -e "${GREEN}[✔] 已生成 _worker.js 与 wrangler.toml${NC}"

# 6. 执行部署
echo -e "\n${YELLOW}[5/5] 正在发布代码至 Cloudflare 全球边缘网络...${NC}"
DEPLOY_OUTPUT=$(npx wrangler deploy)
echo "$DEPLOY_OUTPUT"

DEPLOY_URL=$(echo "$DEPLOY_OUTPUT" | grep -oE 'https://[a-zA-Z0-9.-]+\.workers\.dev' | head -n 1)

if [ -z "$DEPLOY_URL" ]; then
    DEPLOY_URL="https://${PROJECT_NAME}.workers.dev"
fi

PATH_PREFIX="${CUSTOM_PATH:-$UUID}"
PANEL_URL="${DEPLOY_URL}/${PATH_PREFIX}"
SUB_URL="${DEPLOY_URL}/${PATH_PREFIX}/sub"

echo -e "\n${GREEN}======================================================${NC}"
echo -e "${GREEN}             🎉 CFNext 部署成功！          ${NC}"
echo -e "${GREEN}======================================================${NC}"
echo -e "🔹 ${CYAN}Worker 域名:${NC}    ${DEPLOY_URL}"
echo -e "🔹 ${CYAN}管理面板地址:${NC}   ${PANEL_URL}"
echo -e "🔹 ${CYAN}专属订阅地址:${NC}   ${SUB_URL}"
echo -e "🔹 ${CYAN}节点 UUID:${NC}      ${UUID}"
if [ -n "$ADMIN_PASS" ]; then
echo -e "🔹 ${CYAN}管理员密码:${NC}     ${ADMIN_PASS}"
fi
if [ -n "$CUSTOM_PATH" ]; then
echo -e "🔹 ${CYAN}自定义路径:${NC}     /${CUSTOM_PATH}"
fi
echo -e "------------------------------------------------------"
echo -e "${YELLOW}【Prober 节点管理配置参数】：${NC}"
echo -e "  渠道类型:   CFNext"
echo -e "  节点名称:   ${PROJECT_NAME}"
echo -e "  服务域名:   ${DEPLOY_URL}"
echo -e "  节点UUID:   ${UUID}"
if [ -n "$ADMIN_PASS" ]; then
echo -e "  管理密码:   ${ADMIN_PASS}"
fi
echo -e "  自定义路径: ${CUSTOM_PATH}"
echo -e "${GREEN}======================================================${NC}"
