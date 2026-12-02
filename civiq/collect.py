"""Public regulation discovery. Discovery is not legal verification."""
import argparse
import hashlib
import json
import time
from pathlib import Path
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, urldefrag
from urllib.request import Request, urlopen, HTTPRedirectHandler, build_opener
from urllib.robotparser import RobotFileParser

ROOT = "https://fd-ohshima.jp/reiki_2026/"
class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if value and ((tag in ("a", "frame", "iframe") and key in ("href", "src")) or (tag == "img" and key == "src")):
                self.links.append(value)

def allowed(url):
    p = urlsplit(url)
    return p.scheme == "https" and p.netloc == "fd-ohshima.jp" and p.path.startswith("/reiki_2026/") and ".." not in p.path and "%" not in p.path and not p.query

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def discover(root, directory, limit=100):
    directory.mkdir(parents=True, exist_ok=True)
    statefile = directory / "state.json"
    state = json.loads(statefile.read_text()) if statefile.exists() else {"pending": [root], "records": {}}
    if not allowed(root):
        raise ValueError("invalid root")
    opener = build_opener(NoRedirect())
    robot = RobotFileParser()
    with opener.open(Request("https://fd-ohshima.jp/robots.txt", headers={"User-Agent":"CIVIQ-research"}), timeout=20) as response:
        robot.parse(response.read(1000000).decode("utf-8", "replace").splitlines())
    def save():
        tmp = statefile.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2))
        tmp.replace(statefile)
    for _ in range(min(limit, len(state["pending"]) + limit)):
        if not state["pending"]:
            break
        url = state["pending"].pop(0)
        prior = state["records"].get(url, {})
        if prior.get("status") == "fetched":
            continue
        attempts = prior.get("attempts", 0) + 1
        try:
            if not allowed(url) or not robot.can_fetch("CIVIQ-research", url):
                raise ValueError("outside allowed scope or robots denied")
            time.sleep(1)
            with opener.open(Request(url, headers={"User-Agent":"CIVIQ-research"}), timeout=20) as response:
                raw = response.read(10000001)
                if len(raw) > 10000000:
                    raise ValueError("size limit")
                mime = response.headers.get_content_type()
                charset = response.headers.get_content_charset()
            digest = hashlib.sha256(raw).hexdigest()
            (directory / digest).write_bytes(raw)
            if mime == "text/html":
                parser = Links()
                for enc in dict.fromkeys([charset, "utf-8", "cp932", "euc_jp"]):
                    if not enc:
                        continue
                    try:
                        parser.feed(raw.decode(enc))
                        break
                    except UnicodeError:
                        continue
                else:
                    raise ValueError("unknown HTML encoding")
                for link in parser.links:
                    target = urldefrag(urljoin(url, link))[0]
                    if allowed(target) and target not in state["records"] and target not in state["pending"]:
                        state["pending"].append(target)
            state["records"][url] = {"status":"fetched","sha256":digest,"mime":mime,"attempts":attempts}
        except Exception as exc:
            state["records"][url] = {"status":"failed","attempts":attempts,"error":str(exc)}
            if attempts < 3:
                state["pending"].append(url)
        save()
    return state

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--directory", type=Path, default=Path("collection"))
    p.add_argument("--limit", type=int, default=100)
    args = p.parse_args()
    s = discover(ROOT, args.directory, args.limit)
    print(json.dumps({"fetched":sum(r["status"]=="fetched" for r in s["records"].values()),"failed":sum(r["status"]=="failed" for r in s["records"].values()),"pending":len(s["pending"]),"legal_verification_complete":False}))
