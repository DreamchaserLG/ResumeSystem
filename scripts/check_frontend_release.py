"""核对招聘系统的多个入口是否提供同一份前端。"""
import argparse
from hashlib import sha256
import json
import re
from urllib.request import Request, urlopen


def load(base, path):
    request = Request(base.rstrip("/") + path, headers={"Cache-Control": "no-cache"})
    with urlopen(request, timeout=8) as response:
        return response.read()


def fingerprint(base, expected):
    revision = json.loads(load(base, "/release.json"))["revision"]
    if revision != expected:
        raise ValueError(f"{base} 发布提交为 {revision}，预期为 {expected}")
    html = load(base, "/applications")
    entry = re.search(rb'<script[^>]+src="(/assets/[^"]+\.js)"', html)
    if entry is None:
        raise ValueError(f"{base} 缺少前端入口")
    script = load(base, entry[1].decode("ascii"))
    return sha256(html).digest(), sha256(script).digest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision")
    parser.add_argument("urls", nargs="+")
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9a-f]{40}", args.revision):
        parser.error("请传入完整的 Git 提交编号")
    signatures = {fingerprint(url, args.revision) for url in args.urls}
    if len(signatures) != 1:
        raise SystemExit("发布提交匹配，但各入口提供的页面或脚本不同")
    print(f"{len(args.urls)} 个入口均已验证，构建 {args.revision[:12]}")


if __name__ == "__main__":
    main()
