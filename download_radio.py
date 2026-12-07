"""Download radio survey data from a TXT manifest of paths and HTTPS URLs."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
from http.client import IncompleteRead
from itertools import chain, islice
import json
from pathlib import Path
import re
import sys
import tempfile
from functools import partial
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


CHUNK = 1024 * 1024
RETRY_CODES = {408, 429, 500, 502, 503, 504}


def validate_url(url):
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username is not None:
        raise ValueError("Expected an anonymous HTTPS URL")


class HTTPSRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def read_manifest(path):
    seen = set()
    with path.open(encoding="utf-8-sig") as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            try:
                name, url = line.rstrip("\r\n").split("\t")
                if any(
                    part in {".", ".."} or not re.fullmatch(r"[A-Za-z0-9_+.() -]+", part)
                    or part.endswith((".", " "))
                    or re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", part.split(".")[0])
                    for part in name.split("/")
                ):
                    raise ValueError(f"Invalid save path: {name}")
                validate_url(url)
                if name.casefold() in seen:
                    raise ValueError(f"Duplicate save path: {name}")
                seen.add(name.casefold())
            except ValueError as exc:
                raise ValueError(f"{path}:{number}: {exc}") from exc
            yield name, url


def check_payload(path, head, size, content_type=""):
    prefix = head.removeprefix(b"\xef\xbb\xbf").lstrip().lower()
    if not head or content_type in {"text/html", "application/xhtml+xml"} or prefix.startswith(
        (b"<!doctype html", b"<html", b"<head", b"<body", b"<title")
    ):
        raise ValueError("Empty response or HTML page")
    name = path.name.lower()
    if name.endswith((".fits", ".fit", ".fts", ".fits.fz")):
        if not head.startswith(b"SIMPLE  =") or (size is not None and size % 2880):
            raise ValueError("Invalid FITS signature or block size")
    if name.endswith((".gz", ".tgz")) and not head.startswith(b"\x1f\x8b"):
        raise ValueError("Invalid gzip signature")
    if name.endswith(".vot") and b"<votable" not in prefix:
        raise ValueError("Expected a VOTable response")


def transfer(url, target, timeout):
    request = Request(url, headers={"Accept-Encoding": "identity", "User-Agent": "RadioSurveyDownloader/1.0"})
    digest, size = hashlib.sha256(), 0
    with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".part", delete=False) as stream:
        temp = Path(stream.name)
        try:
            with build_opener(HTTPSRedirect()).open(request, timeout=timeout) as response:
                if response.status != 200:
                    raise ValueError(f"Unexpected HTTP status {response.status}")
                expected = response.headers.get("Content-Length")
                expected = int(expected) if expected is not None else None
                head = response.read(8192)
                check_payload(target, head, expected, response.headers.get_content_type())
                for chunk in chain((head,), iter(lambda: response.read(CHUNK), b"")):
                    stream.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
            if expected is not None and size != expected:
                raise OSError(f"Incomplete transfer: expected {expected} bytes, received {size}")
            check_payload(target, head, size)
            stream.close()  # Windows requires the file to be closed before moving it.
            temp.replace(target)
        finally:
            stream.close()
            temp.unlink(missing_ok=True)
    return size, digest.hexdigest()


def download(item, root, retries, timeout):
    name, url = item
    result = {"path": name, "url": url}
    try:
        target = (root / name).resolve()
        if not target.is_relative_to(root):
            raise ValueError("Save path escapes output directory")
        if target.exists():
            digest = hashlib.sha256()
            with target.open("rb") as stream:
                size = target.stat().st_size
                head = stream.read(8192)
                check_payload(target, head, size)
                for chunk in chain((head,), iter(lambda: stream.read(CHUNK), b"")):
                    digest.update(chunk)
            return dict(result, status="existing", bytes=size, sha256=digest.hexdigest())
        target.parent.mkdir(parents=True, exist_ok=True)
        for attempt in range(retries + 1):
            delay = min(30, 2 ** min(attempt, 5))
            try:
                size, sha256 = transfer(url, target, timeout)
                return dict(result, status="downloaded", bytes=size, sha256=sha256)
            except HTTPError as exc:
                if exc.code in {401, 403}:
                    return dict(result, status="restricted", http_status=exc.code, error=str(exc))
                if exc.code not in RETRY_CODES or attempt == retries:
                    raise
                after = exc.headers.get("Retry-After", "")
                if after.isdecimal():
                    delay = max(delay, min(60, int(after)))
            except (OSError, IncompleteRead):
                if attempt == retries:
                    raise
            time.sleep(delay)
    except Exception as exc:
        return dict(result, status="failed", error=str(exc))


def main(survey=None):
    parser = argparse.ArgumentParser(description=__doc__)
    if survey is None:
        parser.add_argument("manifest", type=Path, help="Total or per-project TXT manifest")
    else:
        folder = Path(__file__).resolve().parent / "links-by-project" / survey
        projects = {path.stem: path for path in sorted(folder.glob("*.txt"))}
        if not projects:
            parser.error(f"No project manifests found in {folder}")
        parser.add_argument("--project", choices=projects, help="Download just this project")
    parser.add_argument("--output", type=Path, default=Path("radio_data"))
    parser.add_argument("--workers", type=int, default=1 if survey == "rgz" else 2)
    parser.add_argument("--retries", type=int, default=2)
    parser.add_argument("--timeout", type=float, default=60, help="Socket timeout in seconds")
    parser.add_argument("--limit", type=int, help="Process only the first N records")
    parser.add_argument("--dry-run", action="store_true", help="Validate and count records without downloading")
    args = parser.parse_args()
    if args.workers < 1 or args.retries < 0 or args.timeout <= 0 or (
        args.limit is not None and args.limit < 1
    ):
        parser.error("workers, timeout and limit must be positive, and retries must be nonnegative")
    manifests = [args.manifest] if survey is None else (
        [projects[args.project]] if args.project else list(projects.values())
    )

    def selected_items():
        return islice(chain.from_iterable(map(read_manifest, manifests)), args.limit)

    try:
        count = sum(1 for _ in selected_items())
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(f"{count:,} records", flush=True)
    if args.dry_run:
        return 0
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=True)
    errors = 0
    items = selected_items()
    fetch = partial(download, root=root, retries=args.retries, timeout=args.timeout)
    log_path = root / (f"download-{survey}.jsonl" if survey else "download.jsonl")
    with ThreadPoolExecutor(max_workers=args.workers) as pool, log_path.open("a", encoding="utf-8") as log:
        done = 0
        while batch := list(islice(items, args.workers * 4)):
            for result in pool.map(fetch, batch):
                done += 1
                log.write(json.dumps(result, ensure_ascii=False) + "\n")
                log.flush()
                status = result["status"]
                if status in {"failed", "restricted"}:
                    errors += 1
                    print(f"[{done}/{count}] {status} {result['path']}: {result['error']}", file=sys.stderr)
                elif done % 100 == 0 or done == count or count <= 20:
                    print(f"[{done}/{count}] {status} {result['path']}", flush=True)
    print(f"{count - errors} complete, {errors} failed or restricted. Log: {log_path}")
    return int(errors > 0)


if __name__ == "__main__":
    raise SystemExit(main())
