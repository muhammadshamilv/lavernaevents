"""Render a LOCAL nginx config from deploy/nginx/laverna.conf for the load test.

    python loadtest/nginx/render_conf.py --out RUN_DIR/nginx/laverna.conf \
        [--main 127.0.0.1:18000] [--selfie 127.0.0.1:18001] [--listen 127.0.0.1:18080]

The deploy file is used as it is, with only these changes (each must match
exactly once, or the script stops):
  - the two upstreams point at local TCP ports instead of unix sockets;
  - the port-80 redirect server is dropped;
  - plain HTTP on a local port instead of 443 ssl / http2 (no certificate here).
Everything that decides selfie behaviour (the POST map, limit_conn 5, the
limit_req zones, the JSON 503 with Retry-After, the proxy-headers snippet) is
left untouched. A unified diff against the deploy file is written next to the
output so the report can show exactly what differs.
"""

import argparse
import difflib
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DEPLOY_CONF = REPO / "deploy" / "nginx" / "laverna.conf"


def render(text: str, main: str, selfie: str, listen: str) -> str:
    def once(old: str, new: str, s: str) -> str:
        if s.count(old) != 1:
            raise SystemExit(f"render_conf: expected exactly one {old!r} in {DEPLOY_CONF.name}")
        return s.replace(old, new)

    text = once("server unix:/run/laverna/gunicorn.sock fail_timeout=0;",
                f"server {main} fail_timeout=0;", text)
    text = once("server unix:/run/laverna-selfie/gunicorn.sock fail_timeout=0;",
                f"server {selfie} fail_timeout=0;", text)
    redirect = re.compile(r"server \{\n    listen 80;\n.*?\n\}\n\n", re.S)
    if len(redirect.findall(text)) != 1:
        raise SystemExit("render_conf: expected exactly one port-80 server block")
    text = redirect.sub("", text)
    text = once("    listen 443 ssl;\n", f"    listen {listen};\n", text)
    text = once("    listen [::]:443 ssl;\n", "", text)
    text = once("    http2 on;\n", "", text)
    if "unix:" in text:
        raise SystemExit("render_conf: a unix socket is left in the rendered config")
    return "# GENERATED for a local load test from deploy/nginx/laverna.conf: do not deploy.\n" + text


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    parser.add_argument("--main", default="127.0.0.1:18000")
    parser.add_argument("--selfie", default="127.0.0.1:18001")
    parser.add_argument("--listen", default="127.0.0.1:18080")
    args = parser.parse_args(argv)
    source = DEPLOY_CONF.read_text()
    rendered = render(source, args.main, args.selfie, args.listen)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(rendered)
    diff = difflib.unified_diff(source.splitlines(True), rendered.splitlines(True),
                                "deploy/nginx/laverna.conf", "rendered (load test)")
    out.with_suffix(".diff").write_text("".join(diff))
    return 0


if __name__ == "__main__":
    sys.exit(main())
