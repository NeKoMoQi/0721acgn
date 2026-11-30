"""Register image addresses supplied by the public Bangumi cast API.

Run from the repo with a separate cache directory:
  python frontend/scripts/register-character-portraits.py CACHE_DIR --limit 250
  python frontend/scripts/register-character-portraits.py CACHE_DIR --apply

Only fields for characters already in the 0721 archive are stored.
"""
import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import subprocess
from threading import Event, Lock
import time
from urllib.parse import urlsplit

DATA = Path(__file__).resolve().parents[1] / "public" / "data" / "characters"
AGENT = "NeKoMoQi/0721acgn (https://github.com/NeKoMoQi/0721acgn)"
API = "https://api.bgm.tv/v0/subjects/{}/characters"
WORK_PRIORITY = {"comic": 0, "novel": 1, "galgame": 2, "animation": 3}


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, data):
    output = json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n"
    temp = path.with_suffix(".tmp")
    temp.write_text(output, encoding="utf-8")
    temp.replace(path)


def portrait_for(images):
    source = images.get("large") or images.get("medium") or ""
    url = urlsplit(source)
    path = url.path.removeprefix("/r/400")
    if url.scheme == "https" and url.netloc == "lain.bgm.tv" and path.startswith("/pic/crt/l/"):
        return path + (f"?{url.query}" if url.query else "")
    if not source or url.path == "/img/no_icon_subject.png":
        return None
    return False


def subject_characters(profiles):
    by_subject = defaultdict(set)
    priorities = {}
    for key, profile in profiles.items():
        for work in profile["works"]:
            for subject in work["sources"]:
                by_subject[subject].add(key)
                priority = WORK_PRIORITY[work["type"]]
                priorities[subject] = min(priorities.get(subject, priority), priority)
    order = sorted(by_subject, key=lambda id: (priorities[id], -len(by_subject[id]), id))
    return by_subject, order


def fetch(cache, by_subject, order, limit):
    curl = shutil.which("curl.exe") or shutil.which("curl")
    if not curl:
        raise SystemExit("curl is required to use the OS certificate store")
    pending = [subject for subject in order if not (cache / f"{subject}.json").is_file()][:limit]
    stopped, lock = Event(), Lock()
    next_request = 0.0

    def request(subject):
        nonlocal next_request
        with lock:
            if stopped.is_set():
                return None
            time.sleep(max(0, next_request - time.monotonic()))
            if stopped.is_set():
                return None
            next_request = time.monotonic() + 0.65
        response = subprocess.run(
            [curl, "-sS", "--max-time", "8", "-A", AGENT, "-w", "\n%{http_code}", API.format(subject)],
            capture_output=True,
        )
        body, _, status = response.stdout.rpartition(b"\n")
        if status == b"429":
            stopped.set()
            print("Bangumi requested a pause. Saved completed requests.", flush=True)
            return None
        if response.returncode == 0 and status == b"200":
            try:
                rows = json.loads(body)
                if not isinstance(rows, list):
                    raise ValueError("expected a role list")
                portraits = {}
                for row in rows:
                    id = str(row.get("id"))
                    images = row.get("images")
                    if id not in by_subject[subject] or not isinstance(images, dict):
                        continue
                    portrait = portrait_for(images)
                    if portrait is not False:
                        portraits[id] = portrait
                write(cache / f"{subject}.json", portraits)
                return True
            except (ValueError, TypeError, AttributeError):
                return False
        if status == b"404":
            write(cache / f"{subject}.json", {})
            return True
        return False

    failures = 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        try:
            for index, ok in enumerate(pool.map(request, pending), start=1):
                if ok is None:
                    break
                failures = 0 if ok else failures + 1
                if failures >= 5:
                    print("Stopped after five upstream failures. Saved completed requests.", flush=True)
                    break
                if index % 25 == 0 or index == len(pending):
                    print(f"Processed {index} of {len(pending)} subjects in this batch", flush=True)
        finally:
            stopped.set()


def apply(cache, profiles, files, order):
    portraits = {}
    for id in order:
        source = cache / f"{id}.json"
        if not source.is_file():
            continue
        for key, url in read(source).items():
            if key in profiles and (key not in portraits or portraits[key] is None):
                portraits[key] = url
    changed = 0
    for path, content in files.items():
        people = (profile["person"] for profile in content.values()) if path.name.startswith("profile-") else (
            person for cast in content.values() for person, _ in cast
        )
        updated = False
        for person in people:
            key = str(person["id"])
            if key in portraits and ("portrait" not in person or person["portrait"] != portraits[key]):
                person["portrait"] = portraits[key]
                updated = True
        if updated:
            write(path, content)
            changed += 1
    available = sum(path is not None for path in portraits.values())
    print("Confirmed portraits:", available, "confirmed without image:", len(portraits) - available,
          "updated archive shards:", changed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--limit", type=int, help="maximum new subjects to request, in catalog priority order")
    action.add_argument("--apply", action="store_true", help="write portrait addresses already in the local cache")
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    args.cache.mkdir(parents=True, exist_ok=True)
    files = {p: read(p) for label in ("profile", "work") for p in sorted(DATA.glob(f"{label}-*.json"))}
    profiles = {i: row for p, data in files.items() if p.name.startswith("profile-") for i, row in data.items()}
    by_subject, order = subject_characters(profiles)
    if args.apply:
        apply(args.cache, profiles, files, order)
    else:
        fetch(args.cache, by_subject, order, args.limit)


if __name__ == "__main__":
    main()
