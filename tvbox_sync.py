# -*- coding: utf-8 -*-
"""
TVBox / OK影视 接口自动同步脚本

流程：拉取公开接口 -> 自动识别格式(纯JSON / 随机串**Base64 / 纯Base64)
      -> 校验是否合法TVBox配置 -> 保存到本地 -> 可选推送到GitHub仓库

支持多源自动回退：配置多个上游URL，第一个成功拉取并校验通过的生效。

用法：
  # 1. 只拉取+校验，不推送（先看效果）
  python tvbox_sync.py --dry-run

  # 2. 拉取并保存到本地文件
  python tvbox_sync.py --out mytv.json

  # 3. 拉取并推送到GitHub（本地运行，需token）
  python tvbox_sync.py --token ghp_xxx --user tz1120 --repo omnibox-spider-sources --path tvbox.json

  # 4. 用环境变量提供token（GitHub Actions 里用）
  GITHUB_TOKEN=xxx python tvbox_sync.py --user tz1120 --repo omnibox-spider-sources

配置文件 sync_config.json 示例见同目录。

退出码：0=成功，1=失败（所有源都拉不到或校验失败）
"""
import argparse
import base64
import binascii
import json
import os
import re
import subprocess
import sys
import io
import time
import urllib.parse
import urllib.request
import urllib.error

if hasattr(sys.stdout, "buffer"):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

OKHTTP_UA = "okhttp/3.15"
DEFAULT_CONFIG = "sync_config.json"
DEFAULT_SOURCE = "https://raw.githubusercontent.com/tushen6/Tomorrow/master/tvbox.json"


# ---------------------------------------------------------------- 拉取
def fetch(url, ua=OKHTTP_UA, timeout=25, proxy=None):
    """用 curl 拉取，自动跟随跳转。返回 (text, error)。"""
    cmd = ["curl", "-sS", "-L", "--max-time", str(timeout), "-A", ua,
           "-w", "\n__HTTP_CODE__:%{http_code}"]
    if proxy:
        cmd += ["-x", proxy]
    else:
        # 境内直连，绕开本机代理干扰
        cmd += ["--noproxy", "*"]
    cmd += [url]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout + 5)
        raw = r.stdout.decode("utf-8", errors="replace")
    except Exception as e:
        return None, "请求异常: %s" % e
    m = re.search(r"\n__HTTP_CODE__:(\d+)\s*$", raw)
    code = int(m.group(1)) if m else 0
    text = raw[:m.start()] if m else raw
    if code == 0:
        return None, "无HTTP响应（网络不可达）"
    if code != 200:
        return None, "HTTP %d" % code
    return text, None


# ---------------------------------------------------------------- 解码
def looks_like_json(text):
    t = (text or "").lstrip().lstrip("\ufeff")
    return t.startswith("{") or t.startswith("[")


def try_base64(text):
    """尝试把文本当 base64 解码，成功返回 utf-8 文本，否则 None。"""
    t = re.sub(r"\s+", "", text or "")
    if len(t) < 40:
        return None
    # 补齐 padding
    pad = "=" * (-len(t) % 4)
    try:
        raw = base64.b64decode(t + pad, validate=False)
        s = raw.decode("utf-8", errors="strict")
        return s if (s.lstrip().startswith("{") or s.lstrip().startswith("[")) else None
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None


def decode_payload(text):
    """
    识别接口返回格式并解出 JSON 文本。
    返回 (json_text, format_name) 或 (None, reason)
    """
    if not text:
        return None, "空内容"
    t = text.strip().lstrip("\ufeff")

    # 1) 纯 JSON
    if looks_like_json(t):
        return t, "纯JSON"

    # 2) 随机串**Base64（很多订阅源的防爬格式）
    if "**" in t:
        candidate = t.split("**", 1)[1].strip()
        d = try_base64(candidate)
        if d:
            return d, "随机串**Base64"

    # 3) 纯 Base64
    d = try_base64(t)
    if d:
        return d, "纯Base64"

    # 4) HTML / 其他
    if "<html" in t.lower() or "<!doctype" in t.lower():
        return None, "返回HTML（接口失效或UA不对）"
    return None, "无法识别的内容格式（前80字符: %s）" % t[:80].replace("\n", " ")


# ---------------------------------------------------------------- 校验
def validate_tvbox(json_text):
    """校验是否为合法 TVBox 配置。返回 (是否合法, 站点数, 说明)。"""
    try:
        d = json.loads(json_text)
    except Exception as e:
        return False, 0, "JSON解析失败: %s" % e
    if not isinstance(d, dict):
        return False, 0, "顶层不是对象"

    keys = set(d.keys())
    # 单仓: sites；多仓: urls；LunaTV: api_site
    if "sites" in d:
        sites = d.get("sites")
        if not isinstance(sites, list) or len(sites) == 0:
            return False, 0, "sites 不是非空数组"
        # 检查至少有站点带 api 字段
        valid = [s for s in sites if isinstance(s, dict) and (s.get("api") or s.get("url"))]
        if not valid:
            return False, 0, "sites 中没有有效 api 字段"
        return True, len(sites), "单仓配置，%d 个站点" % len(sites)
    if "urls" in d and isinstance(d.get("urls"), list) and d["urls"]:
        return True, len(d["urls"]), "多仓配置，%d 个子仓" % len(d["urls"])
    if "api_site" in d and isinstance(d.get("api_site"), dict):
        return True, len(d["api_site"]), "LunaTV配置，%d 个站点" % len(d["api_site"])
    return False, 0, "缺少 sites/urls/api_site 字段（actual keys: %s）" % ",".join(list(keys)[:8])


# ---------------------------------------------------------------- GitHub 推送
class GitHub:
    API = "https://api.github.com"

    def __init__(self, token, proxy=None):
        self.token = token
        self.proxy = proxy

    def req(self, method, path, data=None, timeout=60):
        url = self.API + path
        headers = {
            "Authorization": "Bearer " + self.token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "tvbox-sync",
        }
        body = None
        if data is not None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if self.proxy:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({"http": self.proxy, "https": self.proxy}))
        else:
            # 境内直连 api.github.com 通常可达；如需代理用 --proxy
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with opener.open(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            msg = e.read().decode("utf-8", errors="replace")[:300]
            raise RuntimeError("GitHub API HTTP %d: %s" % (e.code, msg))
        except Exception as e:
            raise RuntimeError("GitHub API 请求失败: %s" % e)

    def get_branch(self, user, repo):
        try:
            data = self.req("GET", "/repos/%s/%s" % (user, repo))
            return data.get("default_branch", "main")
        except Exception:
            return "main"

    def get_sha(self, user, repo, path, branch):
        try:
            enc = urllib.parse.quote(path)
            data = self.req("GET", "/repos/%s/%s/contents/%s?ref=%s" % (user, repo, enc, branch))
            return data.get("sha")
        except Exception:
            return None

    def push_file(self, user, repo, path, branch, content, message):
        sha = self.get_sha(user, repo, path, branch)
        b64 = base64.b64encode(content.encode("utf-8")).decode("ascii")
        payload = {"message": message, "content": b64, "branch": branch}
        if sha:
            payload["sha"] = sha
        enc = urllib.parse.quote(path)
        return self.req("PUT", "/repos/%s/%s/contents/%s" % (user, repo, enc), payload)


# ---------------------------------------------------------------- 主流程
def load_config(path):
    if os.path.exists(path):
        try:
            return json.load(open(path, encoding="utf-8"))
        except Exception as e:
            print("配置文件读取失败: %s" % e)
    return {}


def main():
    ap = argparse.ArgumentParser(description="TVBox 接口自动同步")
    ap.add_argument("--config", default=DEFAULT_CONFIG, help="配置文件路径")
    ap.add_argument("--source", action="append", help="上游接口URL（可多次指定，覆盖配置）")
    ap.add_argument("--out", help="保存到的本地文件路径")
    ap.add_argument("--dry-run", action="store_true", help="只拉取校验，不推送")
    ap.add_argument("--token", help="GitHub token（或用 GITHUB_TOKEN 环境变量）")
    ap.add_argument("--user", help="GitHub 用户名")
    ap.add_argument("--repo", help="GitHub 仓库名")
    ap.add_argument("--path", help="仓库内目标文件路径，如 tvbox.json")
    ap.add_argument("--proxy", help="HTTP代理，如 http://127.0.0.1:7890")
    ap.add_argument("--ua", default=OKHTTP_UA, help="请求 User-Agent")
    args = ap.parse_args()

    cfg = load_config(args.config)
    sources = args.source or cfg.get("sources") or [DEFAULT_SOURCE]
    if isinstance(sources, str):
        sources = [sources]
    token = args.token or os.environ.get("GITHUB_TOKEN", "") or cfg.get("token", "")
    user = args.user or cfg.get("user", "tz1120")
    repo = args.repo or cfg.get("repo", "omnibox-spider-sources")
    repo_path = args.path or cfg.get("path", "tvbox.json")
    ua = args.ua or cfg.get("ua", OKHTTP_UA)
    proxy = args.proxy or cfg.get("proxy")

    print("=" * 64)
    print("TVBox 接口自动同步")
    print("=" * 64)
    print("上游源: %d 个" % len(sources))
    for s in sources:
        print("  - %s" % s)
    print()

    json_text, used_source, fmt = None, None, None
    for i, src in enumerate(sources, 1):
        print("[%d/%d] 拉取: %s" % (i, len(sources), src))
        text, err = fetch(src, ua=ua, proxy=proxy)
        if err:
            print("    失败: %s" % err)
            time.sleep(1)
            continue
        decoded, fmt_or_reason = decode_payload(text)
        if not decoded:
            print("    解码失败: %s" % fmt_or_reason)
            time.sleep(1)
            continue
        ok, count, desc = validate_tvbox(decoded)
        if not ok:
            print("    校验失败: %s" % desc)
            time.sleep(1)
            continue
        # 规范化输出：格式化 JSON
        try:
            obj = json.loads(decoded)
            json_text = json.dumps(obj, ensure_ascii=False, indent=2)
        except Exception:
            json_text = decoded
        used_source, fmt = src, fmt_or_reason
        print("    成功: %s | %s | %d 字节" % (fmt, desc, len(json_text)))
        break

    if not json_text:
        print("\n所有上游源均失败，未做更改。")
        sys.exit(1)

    print("\n选中源: %s" % used_source)
    print("格式: %s" % fmt)

    # 保存本地
    out = args.out or cfg.get("out")
    if out:
        import os as _os
        _os.makedirs(_os.path.dirname(_os.path.abspath(out)), exist_ok=True)
        open(out, "w", encoding="utf-8").write(json_text)
        print("本地已保存: %s" % out)

    if args.dry_run:
        print("\n[dry-run] 未推送到 GitHub。")
        print("\n--- 配置预览（前 600 字符）---")
        print(json_text[:600])
        sys.exit(0)

    if not token:
        print("\n未提供 token，跳过推送。")
        print("推送命令示例: python tvbox_sync.py --token <TOKEN> --user %s --repo %s --path %s" %
              (user, repo, repo_path))
        sys.exit(0)

    print("\n推送到 GitHub: %s/%s/%s" % (user, repo, repo_path))
    gh = GitHub(token, proxy=proxy)
    branch = gh.get_branch(user, repo)
    msg = "chore: 自动同步 TVBox 配置 (%s)" % time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        res = gh.push_file(user, repo, repo_path, branch, json_text, msg)
        print("推送成功！分支=%s commit=%s" % (branch, str(res.get("commit", {}).get("sha", ""))[:12]))
    except Exception as e:
        print("推送失败: %s" % e)
        sys.exit(1)

    raw = "https://raw.githubusercontent.com/%s/%s/%s/%s" % (user, repo, branch, repo_path)
    print("\n=== TVBox / OK影视 配置地址 ===")
    print("直连: %s" % raw)
    print("加速: https://gh-proxy.org/%s" % raw)
    print("=" * 64)


if __name__ == "__main__":
    main()
