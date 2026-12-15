import json
import datetime
import asyncio
import html as html_lib
import re
from pathlib import Path

import httpx

# Paths
SCRIPT_DIR = Path(__file__).parent
DATA_DIR = SCRIPT_DIR.parent / "data"
LINKS_JSON = DATA_DIR / "links.json"
README_TEMPLATE_FILE = DATA_DIR / "README.template"
README_FILE = SCRIPT_DIR.parent / "README.md"

TODAY = datetime.datetime.now(datetime.timezone.utc).date().strftime("%Y-%m-%d")
BASE_URL = "https://testflight.apple.com/"
TESTFLIGHT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

FULL_PATTERN = re.compile(r"版本的测试员已满|This beta is full")
# Apple 英文页的撇号在 HTML 里是转义形式（isn&#39;t），先 unescape 再匹配；
# 字符类同时覆盖直引号和弯引号（' / ’），防止 Apple 换用 unicode 引号
NO_PATTERN = re.compile(r"版本目前不接受任何新测试员|This beta isn['’]t accepting any new testers right now")
APP_NAME_PATTERN = re.compile(r"Join the (.+) beta - TestFlight - Apple")
APP_NAME_CH_PATTERN = re.compile(r'加入 Beta 版"(.+)" - TestFlight - Apple')
MISSING_NAMES = {"", "None", "none", "Unknown"}
VALID_PLATFORMS = {'ios', 'ipados', 'macos', 'tvos', 'visionos'}

# Throttling: under burst load Apple serves a generic anti-bot interstitial page
# (title "TestFlight - Apple", no app name) that we cannot read a status from.
# Serialize requests and pace them so we fetch real beta pages.
MAX_CONNECTIONS = 1
MAX_KEEPALIVE_CONNECTIONS = 1
REQUEST_DELAY = 1.0  # minimum gap between two requests, enforced via _REQUEST_LOCK
# asyncio.gather() runs all checks concurrently: a bare "await sleep(DELAY)" in
# each coroutine paces nothing (every task sleeps at t=0, then the requests fire
# back-to-back through the connection pool). Holding this lock across the
# sleep+request pair is what guarantees the gap. This is what let the 2026-06-18
# mass false-flip happen before the lock existed.
_REQUEST_LOCK = asyncio.Lock()

STATUS_INFO = {
    'Y': {'name': 'Available', 'description': 'Apps currently accepting new testers'},
    'F': {'name': 'Full', 'description': 'Apps that have reached their tester limit'},
    'N': {'name': 'No', 'description': 'Apps not currently accepting testers'},
    'D': {'name': 'Removed', 'description': 'Apps that have been removed from TestFlight'}
}

def load_links():
    with open(LINKS_JSON, 'r', encoding='utf-8') as f:
        return json.load(f)

def save_links(links):
    with open(LINKS_JSON, 'w', encoding='utf-8') as f:
        json.dump(links, f, indent=2, ensure_ascii=False)


def parse_platforms_from_string(s: str) -> list:
    """Parse comma-separated platform string into validated list."""
    if not s:
        return []
    parts = [p.strip().lower() for p in s.split(',') if p.strip()]
    return [p for p in parts if p in VALID_PLATFORMS]


def extract_app_name(html: str) -> str:
    app_name_search = APP_NAME_PATTERN.search(html)
    app_name_ch_search = APP_NAME_CH_PATTERN.search(html)
    # 标题里的 & 等字符在 HTML 源码中是实体（&amp;），存储前必须还原为真实字符；
    # README 生成阶段由 escape_markdown_table_cell 统一转义，这里保持裸字符。
    if app_name_search:
        return html_lib.unescape(app_name_search.group(1)).strip()
    if app_name_ch_search:
        return html_lib.unescape(app_name_ch_search.group(1)).strip()
    return ""


def detect_testflight_status(html: str, fallback_status: str = 'N') -> str:
    # 英文 "not accepting" 文案的撇号在源码里是 &#39;（已从 2026-08 存档确认），
    # 直接对原始 HTML 用字面量 ' 匹配会永远失配 → N 状态检测静默失败。
    text = html_lib.unescape(html)
    if NO_PATTERN.search(text):
        return 'N'
    if FULL_PATTERN.search(text):
        return 'F'
    # A genuine beta page always carries the app-specific title; only then is it
    # truly accepting. The generic interstitial/help page Apple serves under
    # rate-limiting contains "TestFlight" but no app name — it must NOT be 'Y'.
    if APP_NAME_PATTERN.search(text) or APP_NAME_CH_PATTERN.search(text):
        return 'Y'
    return fallback_status


def is_page_readable(html: str) -> bool:
    """页面能被识别出任何状态（N/F/Y 标题）才算可读；反爬占位页不可读。"""
    text = html_lib.unescape(html)
    return bool(
        NO_PATTERN.search(text)
        or FULL_PATTERN.search(text)
        or APP_NAME_PATTERN.search(text)
        or APP_NAME_CH_PATTERN.search(text)
    )


async def check_testflight_status(
    session,
    key,
    current_status='N',
    app_name=None,
    retry=5,
    include_html=False,
):
    """Fetch TestFlight status and app name for a join code."""
    resolved_name = app_name or ""

    for i in range(retry):
        try:
            async with _REQUEST_LOCK:
                await asyncio.sleep(REQUEST_DELAY)
                resp = await session.get(
                    f'/join/{key}',
                    headers={'User-Agent': TESTFLIGHT_USER_AGENT},
                    timeout=10.0,
                )

            if resp.status_code == 404:
                result = (key, 'D', resolved_name)
                return (*result, "") if include_html else result

            resp.raise_for_status()
            html_content = resp.text
            status = detect_testflight_status(html_content, current_status)
            fetched_name = extract_app_name(html_content)

            if not is_page_readable(html_content):
                # 不可读页（反爬占位页）会走 fallback 保留旧状态——这是故意设计，
                # 但必须显式警告，否则旧状态会被无限静默延续（2026-11 Auki 事故）
                print(f"[warn] {key} - unreadable page (anti-bot interstitial?), keeping status '{current_status}'")

            if (not resolved_name or resolved_name in MISSING_NAMES) and fetched_name:
                resolved_name = fetched_name

            result = (key, status, resolved_name)
            return (*result, html_content) if include_html else result
        except httpx.TimeoutException:
            error_name = "Timeout"
        except Exception as e:
            error_name = type(e).__name__

        if i < retry - 1:
            wait_time = 2 ** i
            print(f"[warn] {key} - {error_name}, waiting {wait_time}s before retry ({i+1}/{retry})")
            await asyncio.sleep(wait_time)

    print(f"[warn] {key} - Failed after {retry} retries, using default values")
    result = (key, current_status, resolved_name)
    return (*result, "") if include_html else result


def escape_markdown_table_cell(value) -> str:
    text = str(value).replace("\r\n", "<br>").replace("\n", "<br>").replace("\r", "<br>")
    return text.replace("|", r"\|")


def generate_platform_section(table_name, links_data):
    """从 links.json 直接生成平台部分的 markdown 内容"""
    all_links = links_data.get("_links", {})
    
    # 获取该平台的所有应用
    table_links = {
        link_id: info for link_id, info in all_links.items()
        if table_name in info.get("tables", [])
    }
    
    if not table_links:
        return ""
    
    markdown = []
    
    for status_code in ['Y', 'F', 'N', 'D']:
        # 按状态过滤和排序应用
        apps = sorted(
            [
                {
                    'app_name': info['app_name'],
                    'testflight_link': link_id,
                    'status': info['status'],
                    'last_modify': info['last_modify']
                }
                for link_id, info in table_links.items()
                if info['status'] == status_code
            ],
            key=lambda x: x['app_name'].lower()
        )
        
        if not apps:
            continue
        
        status_data = STATUS_INFO[status_code]
        app_count = len(apps)
        
        # 生成分类
        markdown.append(f"<details {'open' if status_code == 'Y' else ''}>\n")
        markdown.append(f"<summary><strong>{status_data['name']} ({app_count} app{'s' if app_count != 1 else ''})</strong> - {status_data['description']}</summary>\n\n")
        
        if status_code == 'Y':
            markdown.append(f"_✅ These {app_count} apps are currently accepting new testers! Click the links to join._\n\n")
        elif status_code == 'F':
            markdown.append(f"_⚠️ These {app_count} apps have reached their tester limit. Try checking back later._\n\n")
        
        markdown.append("| Name | TestFlight Link | Status | Last Updated |\n")
        markdown.append("| --- | --- | --- | --- |\n")
        
        for app in apps:
            full_link = f"https://testflight.apple.com/join/{app['testflight_link']}"
            app_name = escape_markdown_table_cell(app['app_name'])
            status = escape_markdown_table_cell(app['status'])
            last_modify = escape_markdown_table_cell(app['last_modify'])
            markdown.append(f"| {app_name} | [{full_link}]({full_link}) | {status} | {last_modify} |\n")
        
        markdown.append("\n</details>\n\n")

    return "".join(markdown)

def renew_readme():
    if not README_TEMPLATE_FILE.exists():
        print(f"Error: Template file {README_TEMPLATE_FILE} not found")
        return

    links_data = load_links()
    
    with open(README_TEMPLATE_FILE, 'r', encoding='utf-8') as f:
        template = f.read()

    content = template
    
    # 从 links.json 生成平台内容
    platform_map = {
        "iOS_APPS": ("ios", "## iOS App List\n\n"),
        "iPadOS_APPS": ("ipados", "## iPadOS App List\n\n"),
        "macOS_APPS": ("macos", "## macOS App List\n\n"),
        "tvOS_APPS": ("tvos", "## tvOS App List\n\n"),
        "visionOS_APPS": ("visionos", "## visionOS App List\n\n"),
    }
    
    for placeholder, (table_name, heading) in platform_map.items():
        platform_content = generate_platform_section(table_name, links_data)
        # 只在有内容时才包含标题
        if platform_content.strip():
            content = content.replace(f"#{{{placeholder}}}", heading + platform_content)
        else:
            # 如果没有内容，只删除占位符
            content = content.replace(f"#{{{placeholder}}}", "")
    
    # 读取并插入 signup.md 文件内容
    signup_file = DATA_DIR / "signup.md"
    if signup_file.exists():
        try:
            with open(signup_file, 'r', encoding='utf-8') as f:
                signup_content = f.read()
            # 从第一个 # 开始提取内容（跳过文件头注释）
            content = content.replace("#{SIGNUP_APPS}", signup_content)
        except Exception as e:
            print(f"[warn] Failed to read signup.md: {e}")
            content = content.replace("#{SIGNUP_APPS}", "")
    else:
        content = content.replace("#{SIGNUP_APPS}", "")

    with open(README_FILE, 'w', encoding='utf-8') as f:
        f.write(content)
