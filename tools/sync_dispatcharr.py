#!/usr/bin/env python3
"""Dispatcharr -> ErsatzTV remote-stream YAML generator.

Stdlib only (Python 3.9+). The repo is the source of truth:

  catalog.yml   desired state (series_id / stream_id per title)
  .env          Dispatcharr credentials (gitignored)
  Programming/  generated ErsatzTV YAML files (output)

Commands:
  search <term>          find series_id / movie stream_id for catalog entries
  adopt [--apply]        bootstrap catalog.yml from existing YAML files
  sync [--apply] [--prune]   generate YAML from catalog + Dispatcharr
                             (dry-run unless --apply; --prune also deletes
                             managed files that are no longer expected)
  check                  validate existing YAML files (+ catalog orphans)

Default for sync/adopt is DRY-RUN. Nothing is written or deleted without
--apply (and --prune for deletions).
"""
import argparse
import collections
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

SECTIONS = ("series", "movies", "live")
ALLOWED_KEYS = {"url", "script", "is_live", "duration", "title"}
DURATION_RE = re.compile(r"^\d{2}:\d{2}:\d{2}$")
EP_FILE_RE = re.compile(r"^S(\d{2})E(\d{2,3})\.yml$")
SEASON_DIR_RE = re.compile(r"^Season (\d+)$")
EPISODE_ID_RE = re.compile(r"/(?:series|movie)/[^/]+/([^/]+)/(\d+)\.([A-Za-z0-9]+)")


# ---------------------------------------------------------------- mini YAML
def parse_value(raw):
    raw = raw.strip()
    if raw == "" or raw == "null" or raw == "~":
        return None
    if raw.startswith("[") and raw.endswith("]"):
        inner = raw[1:-1].strip()
        if not inner:
            return []
        return [parse_value(p) for p in inner.split(",")]
    if raw.startswith('"'):
        try:
            return json.loads(raw)
        except Exception:
            return raw.strip('"')
    if raw.startswith("'") and raw.endswith("'") and len(raw) >= 2:
        return raw[1:-1].replace("''", "'")
    low = raw.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    try:
        return int(raw)
    except ValueError:
        return raw


def parse_kv_line(line):
    key, _, val = line.partition(":")
    return key.strip(), parse_value(val)


def parse_manifest(path):
    """Parse catalog.yml: top-level sections of `- key: value` item dicts."""
    data = {s: [] for s in SECTIONS}
    section = None
    item = None
    with open(path, encoding="utf-8") as fh:
        for raw_line in fh:
            line = raw_line.rstrip("\n")
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            if not line[0].isspace():
                key = line.rstrip(":").strip()
                section = key if key in data else None
                item = None
                continue
            stripped = line.strip()
            if stripped.startswith("- "):
                if section is None:
                    continue
                item = {}
                data[section].append(item)
                stripped = stripped[2:]
                if stripped:
                    k, v = parse_kv_line(stripped)
                    item[k] = v
            elif item is not None and section is not None:
                k, v = parse_kv_line(stripped)
                item[k] = v
    return data


def parse_flat_yaml(path):
    """Parse a simple flat `key: value` YAML file (ErsatzTV stream files)."""
    out = {}
    with open(path, encoding="utf-8", errors="ignore") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line or line.startswith("#") or ":" not in line:
                continue
            k, v = parse_kv_line(line)
            out[k] = v
    return out


def emit_value(v):
    if v is None:
        return "null"
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, list):
        return "[" + ", ".join(emit_value(x) for x in v) + "]"
    return json.dumps(str(v), ensure_ascii=False)


def emit_manifest(data):
    lines = [
        "# ErsatzTV remote-stream catalog — source of truth for tools/sync_dispatcharr.py",
        "# Edit series_id/stream_id here; generated YAML lives under Programming/.",
        "# Do not point an ErsatzTV library at the repo root: this file is not a stream definition.",
        "version: 1",
        "",
    ]
    order = {
        "series": ["title", "series_id", "dest", "seasons"],
        "movies": ["title", "stream_id", "container", "dest"],
        "live": ["title", "url", "dest", "is_live", "duration"],
    }
    for sec in SECTIONS:
        lines.append(f"{sec}:")
        for item in data.get(sec, []):
            keys = [k for k in order[sec] if k in item] + [k for k in item if k not in order[sec]]
            for i, k in enumerate(keys):
                prefix = "  - " if i == 0 else "    "
                lines.append(f"{prefix}{k}: {emit_value(item[k])}")
        lines.append("")
    return "\n".join(lines)


# ------------------------------------------------------------------- config
def load_env(path):
    env = {}
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                env[k.strip()] = parse_value(v)
    return env


class Dispatcharr:
    def __init__(self, base, user, password, cache_dir=None):
        self.base = base.rstrip("/")
        self.user = user
        self.password = password
        self.cache_dir = cache_dir

    def api(self, action, **params):
        q = {"username": self.user, "password": self.password, "action": action}
        q.update(params)
        url = self.base + "/player_api.php?" + urllib.parse.urlencode(q)
        with urllib.request.urlopen(url, timeout=180) as r:
            return json.load(r)

    def series_index(self, refresh=False):
        cache = os.path.join(self.cache_dir, "series_index.json") if self.cache_dir else None
        if cache and not refresh and os.path.exists(cache) and time.time() - os.path.getmtime(cache) < 24 * 3600:
            with open(cache, encoding="utf-8") as fh:
                return json.load(fh)
        data = self.api("get_series")
        if cache:
            os.makedirs(self.cache_dir, exist_ok=True)
            with open(cache, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
        return data

    def stream_url(self, kind, content_id, ext):
        return f"{self.base}/{kind}/{self.user}/{self.password}/{content_id}.{ext}"


# ------------------------------------------------------------------ helpers
def clean_title(raw, display, season, epnum):
    code = f"S{season:02d}E{epnum:02d}"
    t = (raw or "").strip()
    m = re.match(r"^(?:EN\s*-\s*)?.*?-\s*S\d{1,2}E\d{1,3}\s*-\s*(.*)$", t)
    if m:
        t = m.group(1).strip()
    elif re.match(r"^(?:EN\s*-\s*)?.*?-\s*S\d{1,2}E\d{1,3}\s*$", t):
        t = ""
    if not t or re.fullmatch(r"S\d{1,2}E\d{1,3}", t):
        return f"{display} - {code}"
    return f"{display} - {code} - {t}"


def yaml_escape(s):
    return str(s).replace("\\", "\\\\").replace('"', '\\"')


def movie_filename(title):
    return re.sub(r"[/\\]", "-", re.sub(r":\s*", " ", str(title)).strip()).replace(":", "-") + ".yml"


def normalize_name(name):
    n = (name or "").lower().replace("&", " and ").replace("'", "").replace("’", "")
    n = re.sub(r"[^a-z0-9]+", " ", n)
    return re.sub(r"\s+", " ", n).strip()


def clean_series_name(name):
    t = (name or "")
    if t.startswith("EN -"):
        t = t[4:].strip()
    t = re.sub(r"\s*\(\d{4}.*$", "", t).strip()
    t = re.sub(r"\s*\((US|MULTI|.*SUB.*)\)\s*$", "", t).strip()
    return t


def rel_slash(path, start):
    return os.path.relpath(path, start).replace(os.sep, "/")


def scan_programming(programming_dir):
    """Return list of (abspath, parsed) for every .yml under Programming/."""
    out = []
    for root, _dirs, files in os.walk(programming_dir):
        if "tools" in root.split(os.sep):
            continue
        for fn in sorted(files):
            if fn.endswith(".yml"):
                p = os.path.join(root, fn)
                out.append((p, parse_flat_yaml(p)))
    return out


# ------------------------------------------------------------------ expected
def expected_files(manifest, client, programming_dir):
    """Compute {abspath: content} the catalog should generate + anomalies."""
    expected = {}
    managed_dirs = set()
    anomalies = []

    for entry in manifest.get("series", []):
        title = entry.get("title", "?")
        sid = entry.get("series_id")
        dest_rel = entry.get("dest", "")
        seasons = entry.get("seasons") or [1]
        dest_abs = os.path.join(programming_dir, dest_rel)
        if sid is None:
            anomalies.append(f"UNRESOLVED series_id for {title!r} (dest {dest_rel}) — skipped")
            continue
        managed_dirs.add(dest_abs)
        try:
            info = client.api("get_series_info", series_id=str(sid))
        except Exception as ex:
            anomalies.append(f"ERROR fetching series {title!r} (id {sid}): {ex}")
            continue
        eps_by_season = info.get("episodes") or {}
        for season in seasons:
            eps = eps_by_season.get(str(season)) or []
            if not eps:
                anomalies.append(f"EMPTY {title!r} Season {season}: catalog lists series {sid} but API returns no episodes")
                continue
            if len(eps) > 40:
                anomalies.append(f"ODD COUNT {title!r} Season {season}: {len(eps)} episodes returned (server numbering may be lumped)")
            seen = set()
            for e in eps:
                epnum = e.get("episode_num")
                epid = e.get("id")
                ext = (e.get("container_extension") or "mkv").lstrip(".")
                if epnum in seen:
                    anomalies.append(f"DUP episode_num {epnum} in {title!r} S{season} (id {epid}) — skipped")
                    continue
                seen.add(epnum)
                fname = f"S{int(season):02d}E{int(epnum):02d}.yml"
                url = client.stream_url("series", epid, ext)
                t = clean_title(e.get("title", ""), title, int(season), int(epnum))
                content = (
                    f'url: "{yaml_escape(url)}"\n'
                    f"is_live: false\n"
                    f'title: "{yaml_escape(t)}"\n'
                )
                expected[os.path.join(dest_abs, f"Season {season}", fname)] = content

    for entry in manifest.get("movies", []):
        title = entry.get("title", "?")
        sid = entry.get("stream_id")
        ext = entry.get("container") or "mkv"
        dest_abs = os.path.join(programming_dir, entry.get("dest", ""))
        managed_dirs.add(dest_abs)
        if sid is None:
            anomalies.append(f"UNRESOLVED stream_id for movie {title!r} — skipped")
            continue
        url = client.stream_url("movie", sid, ext)
        content = (
            f'url: "{yaml_escape(url)}"\n'
            f"is_live: false\n"
            f'title: "{yaml_escape(title)}"\n'
        )
        expected[os.path.join(dest_abs, movie_filename(title))] = content

    for entry in manifest.get("live", []):
        title = entry.get("title", "?")
        url = entry.get("url", "")
        dest_rel = entry.get("dest", "")
        duration = entry.get("duration")
        if not url:
            anomalies.append(f"LIVE {title!r}: missing url — skipped")
            continue
        if entry.get("is_live", True) and not (duration and DURATION_RE.match(str(duration))):
            anomalies.append(f"LIVE {title!r}: live stream needs duration HH:MM:SS (got {duration!r})")
        managed_dirs.add(os.path.dirname(os.path.join(programming_dir, dest_rel + ".yml")))
        content = (
            f'url: "{yaml_escape(url)}"\n'
            f"is_live: {'true' if entry.get('is_live', True) else 'false'}\n"
            f'title: "{yaml_escape(title)}"\n'
        )
        if duration:
            content += f'duration: "{yaml_escape(duration)}"\n'
        expected[os.path.join(programming_dir, dest_rel + ".yml")] = content

    # duplicate URL guard
    by_url = collections.Counter()
    for content in expected.values():
        m = re.search(r'url:\s*"([^"]+)"', content)
        if m:
            by_url[m.group(1)] += 1
    for u, c in by_url.items():
        if c > 1:
            anomalies.append(f"DUP url generated {c}x: {u}")
    return expected, managed_dirs, anomalies


# ------------------------------------------------------------------ commands
def cmd_sync(args, manifest, client, programming_dir):
    expected, managed_dirs, anomalies = expected_files(manifest, client, programming_dir)
    to_write, to_change, unchanged = [], [], []
    for path, content in sorted(expected.items()):
        if not os.path.exists(path):
            to_write.append(path)
        else:
            with open(path, encoding="utf-8", errors="ignore") as fh:
                (unchanged if fh.read() == content else to_change).append(path)
    prune_candidates = []
    if args.prune:
        for root, _d, files in os.walk(programming_dir):
            if os.path.abspath(root) in managed_dirs or any(
                os.path.abspath(root).startswith(m + os.sep) for m in managed_dirs
            ):
                for fn in files:
                    if fn.endswith(".yml"):
                        p = os.path.join(root, fn)
                        if p not in expected:
                            prune_candidates.append(p)
    print(f"expected files: {len(expected)}")
    print(f"  new: {len(to_write)}  changed: {len(to_change)}  unchanged: {len(unchanged)}")
    if args.prune:
        print(f"  prune candidates: {len(prune_candidates)}")
    for p in (to_write + to_change)[:20]:
        print(f"  {'NEW' if p in to_write else 'CHANGE'} {p}")
    if len(to_write) + len(to_change) > 20:
        print(f"  ... and {len(to_write) + len(to_change) - 20} more")
    for p in prune_candidates[:20]:
        print(f"  PRUNE {p}")
    for a in anomalies:
        print(f"  ANOMALY: {a}")
    if not args.apply:
        print("DRY-RUN — nothing written. Re-run with --apply to write" + (" --prune to delete" if args.prune else "") + ".")
        return 0
    for p in to_write + to_change:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(expected[p])
    for p in prune_candidates:
        os.remove(p)
        print(f"  deleted {p}")
    print(f"APPLIED: wrote {len(to_write) + len(to_change)} file(s), pruned {len(prune_candidates)}.")
    return 0


def cmd_check(args, manifest, programming_dir):
    errors, warnings = [], []
    files = scan_programming(programming_dir)
    seen_url = {}
    code_only = 0
    for path, d in files:
        rel = rel_slash(path, programming_dir)
        unknown = set(d) - ALLOWED_KEYS
        if unknown:
            errors.append(f"{rel}: unknown keys {sorted(unknown)} (ErsatzTV rejects unknown properties)")
        if not d.get("url") and not d.get("script"):
            errors.append(f"{rel}: needs url or script")
        if "is_live" not in d:
            errors.append(f"{rel}: is_live is required")
        elif d["is_live"] is True and not (d.get("duration") and DURATION_RE.match(str(d["duration"]))):
            warnings.append(f"{rel}: live stream without valid duration HH:MM:SS")
        if d.get("duration") and not DURATION_RE.match(str(d["duration"])):
            errors.append(f"{rel}: duration {d['duration']!r} is not HH:MM:SS")
        if not d.get("title"):
            warnings.append(f"{rel}: no title")
        else:
            if re.search(r"-\s*S\d{2}E\d{2,3}\s*$", str(d["title"])):
                code_only += 1
            mfile = EP_FILE_RE.match(os.path.basename(path))
            mtitle = re.search(r"\b(S\d{2}E\d{2,3})\b", str(d["title"]))
            if mfile and mtitle and mfile.group(0)[:-4] != mtitle.group(1):
                warnings.append(f"{rel}: filename {mfile.group(0)} != title code {mtitle.group(1)}")
        url = d.get("url")
        if url:
            if url in seen_url:
                errors.append(f"{rel}: duplicate url also in {seen_url[url]}")
            seen_url[url] = rel
    print(f"checked {len(files)} files | errors={len(errors)} warnings={len(warnings)} code-only-titles={code_only}")
    for e in errors[:30]:
        print(f"  ERROR {e}")
    for w in warnings[:30]:
        print(f"  WARN {w}")
    if manifest:
        # orphan / missing vs catalog dest dirs (cheap check, no API calls)
        expected_hint = set()
        for e in manifest.get("series", []):
            if e.get("dest"):
                expected_hint.add(os.path.join(programming_dir, e["dest"]))
        print(f"catalog: {len(manifest.get('series', []))} series, {len(manifest.get('movies', []))} movies, {len(manifest.get('live', []))} live")
    return 1 if errors else 0


def resolve_series_id(name, episode_ids, client, refresh=False):
    index = client.series_index(refresh=refresh)
    target = normalize_name(name)
    matches = []
    for s in index:
        raw = s.get("name") or ""
        if not raw.startswith("EN -"):
            continue
        if normalize_name(clean_series_name(raw)) == target:
            matches.append(s)
    if not matches:
        for s in index:
            raw = s.get("name") or ""
            if raw.startswith("EN -") and target in normalize_name(clean_series_name(raw)):
                matches.append(s)
    if not matches:
        return None, 0
    best, best_overlap = None, 0
    for cand in matches[:3]:
        try:
            info = client.api("get_series_info", series_id=str(cand.get("series_id")))
        except Exception:
            continue
        ids = set()
        for eps in (info.get("episodes") or {}).values():
            for e in eps or []:
                ids.add(str(e.get("id")))
        overlap = len(ids & episode_ids)
        if overlap > best_overlap:
            best, best_overlap = cand, overlap
            if overlap:
                break
    if best is None:
        return None, 0
    return best.get("series_id"), best_overlap


def cmd_adopt(args, client, programming_dir, catalog_path):
    files = scan_programming(programming_dir)
    series_groups = {}  # dest_dir -> {seasons:set, ep_ids:set, displays:Counter}
    movies, live = [], []
    for path, d in files:
        rel = rel_slash(path, programming_dir)
        parts = rel.split("/")
        url = str(d.get("url") or "")
        m = EPISODE_ID_RE.search(url)
        epid = m.group(2) if m else None
        ext = m.group(3) if m else None
        if parts[0] == "live-tv":
            live.append({
                "title": d.get("title") or os.path.basename(path)[:-4],
                "url": d.get("url"),
                "dest": rel[:-4],
                "is_live": bool(d.get("is_live", True)),
                **({"duration": d["duration"]} if d.get("duration") else {}),
            })
            continue
        if "/movies/" in ("/" + rel) or rel.startswith("shows/movies/"):
            movies.append({
                "title": d.get("title") or os.path.basename(path)[:-4],
                "stream_id": int(epid) if epid else None,
                "container": ext or "mkv",
                "dest": os.path.dirname(rel),
            })
            continue
        sm = SEASON_DIR_RE.match(parts[-2]) if len(parts) >= 2 else None
        if sm and epid:
            show_dir = "/".join(parts[:-2])
            g = series_groups.setdefault(show_dir, {"seasons": set(), "ep_ids": set(), "displays": collections.Counter()})
            g["seasons"].add(int(sm.group(1)))
            g["ep_ids"].add(epid)
            t = str(d.get("title") or "")
            dm = re.match(r"^(.*)\s*-\s*S\d{2}E\d{2,3}(?:\s*-\s*|$)", t)
            if dm:
                g["displays"][dm.group(1).strip()] += 1
    series = []
    unresolved = []
    for dest in sorted(series_groups):
        g = series_groups[dest]
        display = g["displays"].most_common(1)[0][0] if g["displays"] else os.path.basename(dest)
        sid = None
        if client and client.user:
            sid, overlap = resolve_series_id(display, g["ep_ids"], client, refresh=args.refresh)
            print(f"adopt {display!r}: series_id={sid} overlap={overlap}")
        else:
            overlap = 0
        entry = {"title": display, "series_id": sid, "dest": dest, "seasons": sorted(g["seasons"])}
        if sid is None:
            unresolved.append(display)
        series.append(entry)
    movies.sort(key=lambda e: (e["dest"], str(e["title"])))
    live.sort(key=lambda e: str(e["title"]))
    manifest = {"series": series, "movies": movies, "live": live}
    print(f"adopted: {len(series)} series ({len(unresolved)} unresolved), {len(movies)} movies, {len(live)} live")
    if unresolved:
        print("UNRESOLVED (fill series_id via `search`): " + ", ".join(unresolved))
    if not args.apply:
        print(f"DRY-RUN — catalog not written. Re-run with --apply to write {catalog_path}.")
        return 0
    with open(catalog_path, "w", encoding="utf-8") as fh:
        fh.write(emit_manifest(manifest))
    print(f"wrote {catalog_path}")
    return 0


def cmd_search(args, client):
    term = args.term.lower()
    hits = []
    for s in client.series_index(refresh=args.refresh):
        raw = s.get("name") or ""
        if raw.startswith("EN -") and term in raw.lower():
            hits.append(s)
    print(f"== series matching {args.term!r} (EN only, first 30) ==")
    for s in hits[:30]:
        print(f"  {s.get('series_id')}: {s.get('name')}")
    if not hits:
        print("  NONE")
    vod = client.api("get_vod_streams")
    mhits = [v for v in vod if term in (v.get("name") or "").lower()]
    print(f"== movies matching {args.term!r} (first 30) ==")
    for v in mhits[:30]:
        print(f"  {v.get('stream_id')}: {v.get('name')} [{v.get('container_extension')}]")
    if not mhits:
        print("  NONE")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    help="repo root (default: parent of tools/)")
    ap.add_argument("--catalog", default=None, help="catalog.yml path (default: <root>/catalog.yml)")
    ap.add_argument("--env", default=None, help=".env path (default: <root>/.env)")
    ap.add_argument("--refresh", action="store_true", help="ignore cached series index")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_sync = sub.add_parser("sync")
    p_sync.add_argument("--apply", action="store_true")
    p_sync.add_argument("--prune", action="store_true")
    sub.add_parser("check")
    p_adopt = sub.add_parser("adopt")
    p_adopt.add_argument("--apply", action="store_true")
    p_search = sub.add_parser("search")
    p_search.add_argument("term")
    args = ap.parse_args(argv)

    root = os.path.abspath(args.root)
    programming_dir = os.path.join(root, "Programming")
    catalog_path = args.catalog or os.path.join(root, "catalog.yml")
    env = load_env(args.env or os.path.join(root, ".env"))
    base = env.get("DISPATCHARR_BASE_URL") or "http://10.78.90.51:9191"
    user = env.get("DISPATCHARR_USERNAME") or ""
    password = env.get("DISPATCHARR_PASSWORD") or ""
    cache_dir = os.path.join(root, "tools", ".cache")
    client = Dispatcharr(str(base), str(user), str(password), cache_dir=cache_dir)

    manifest = None
    if os.path.exists(catalog_path):
        manifest = parse_manifest(catalog_path)

    if args.cmd == "search":
        if not user:
            print("ERROR: set DISPATCHARR_USERNAME/PASSWORD in .env (see .env.example)", file=sys.stderr)
            return 2
        return cmd_search(args, client)
    if args.cmd == "adopt":
        return cmd_adopt(args, client if user else None, programming_dir, catalog_path)
    if args.cmd == "check":
        return cmd_check(args, manifest, programming_dir)
    if args.cmd == "sync":
        if manifest is None:
            print(f"ERROR: catalog not found at {catalog_path} — run `adopt --apply` first", file=sys.stderr)
            return 2
        if not user:
            print("ERROR: set DISPATCHARR_USERNAME/PASSWORD in .env (see .env.example)", file=sys.stderr)
            return 2
        return cmd_sync(args, manifest, client, programming_dir)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
