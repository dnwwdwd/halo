#!/usr/bin/env python3
import argparse
import json
import time
import urllib.error
import urllib.request
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

ROOT = Path(__file__).resolve().parents[1]
DATAV_URL = "https://geo.datav.aliyun.com/areas_v3/bound/{code}_full.json"
NOMINATIM_SEARCH_URL = "https://nominatim.openstreetmap.org/search"
OPEN_METEO_GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
OSRM_BASE_URL = "https://router.project-osrm.org"
OSM_TILE_TEMPLATE = "https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
CARTO_TILE_TEMPLATE = "https://{s}.basemaps.cartocdn.com/light_all/{z}/{x}/{y}.png"
DEFAULT_UA = "Mozilla/5.0 DriveEscape-LazyCat"
CACHE_TTL_SECONDS = 24 * 60 * 60
_geo_cache = {}


class DriveEscapeHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, directory=None, **kwargs):
        super().__init__(*args, directory=directory, **kwargs)

    def _send_json(self, data, status=200):
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send_bytes(payload, status=status, content_type="application/json; charset=utf-8")

    def _send_bytes(self, payload, status=200, content_type="application/json", cache_control="no-cache"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Cache-Control", cache_control)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            # Client closed connection before response flush (common on navigation/cancel).
            return

    def _proxy_request(self, tag, target, method="GET", body=None, headers=None, timeout=30):
        req_headers = {"User-Agent": DEFAULT_UA}
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(target, data=body, headers=req_headers, method=method)

        started_at = time.time()
        print(f"[{tag}] start method={method} target={target} timeout={timeout}s")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = resp.read()
                status = getattr(resp, "status", 200)
                content_type = resp.headers.get("Content-Type", "application/json")
            elapsed_ms = int((time.time() - started_at) * 1000)
            print(f"[{tag}] success status={status} ms={elapsed_ms} bytes={len(payload)}")
            return status, content_type, payload
        except urllib.error.HTTPError as exc:
            payload = exc.read() or str(exc).encode("utf-8")
            content_type = exc.headers.get("Content-Type", "application/json") if exc.headers else "application/json"
            elapsed_ms = int((time.time() - started_at) * 1000)
            preview = payload[:180].decode("utf-8", errors="ignore").replace("\n", " ")
            print(f"[{tag}] upstream_http status={exc.code} ms={elapsed_ms} bytes={len(payload)} body={preview!r}")
            return exc.code, content_type, payload
        except Exception as exc:
            elapsed_ms = int((time.time() - started_at) * 1000)
            print(f"[{tag}] failed ms={elapsed_ms} err={exc}")
            payload = json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8")
            return 502, "application/json; charset=utf-8", payload

    def _handle_geo(self, parsed):
        code = parse_qs(parsed.query).get("code", [""])[0].strip()
        if not code.isdigit():
            print(f"[api/geo] invalid code={code!r}")
            return self._send_json({"error": "invalid code"}, status=400)

        now = time.time()
        cached = _geo_cache.get(code)
        if cached and cached["expire_at"] > now:
            body = cached["body"]
            content_type = cached["content_type"]
            print(f"[api/geo] code={code} cache=hit bytes={len(body)}")
            return self._send_bytes(body, status=200, content_type=content_type, cache_control="public, max-age=86400")

        target = DATAV_URL.format(code=code)
        status, content_type, body = self._proxy_request(
            "api/geo",
            target,
            headers={
                "Referer": "https://datav.aliyun.com/",
            },
            timeout=30,
        )
        if status == 404:
            # Some county-level admin codes are missing in DataV; return empty collection to avoid noisy hard failures.
            body = b'{"type":"FeatureCollection","features":[]}'
            content_type = "application/json; charset=utf-8"
            status = 200
        if status == 200 and body:
            _geo_cache[code] = {
                "body": body,
                "content_type": content_type,
                "expire_at": now + CACHE_TTL_SECONDS,
            }
        return self._send_bytes(body, status=status, content_type=content_type, cache_control="public, max-age=86400")

    def _handle_nominatim(self, parsed):
        params = parse_qs(parsed.query)
        if not parsed.query or not params.get("q", [""])[0].strip():
            return self._send_json({"error": "missing query"}, status=400)
        target = f"{NOMINATIM_SEARCH_URL}?{parsed.query}"
        status, content_type, body = self._proxy_request(
            "api/nominatim",
            target,
            headers={"Referer": "https://nominatim.openstreetmap.org/"},
            timeout=20,
        )
        if status not in (403, 429, 500, 502, 503, 504):
            return self._send_bytes(body, status=status, content_type=content_type)

        query = params.get("q", [""])[0].strip()
        try:
            limit = int(params.get("limit", ["8"])[0])
        except ValueError:
            limit = 8
        limit = max(1, min(limit, 10))
        accept_lang = params.get("accept-language", ["en"])[0]
        language = (accept_lang.split(",")[0].strip() or "en").split("-")[0]
        fallback_query = urlencode(
            {
                "name": query,
                "count": str(limit),
                "language": language,
                "format": "json",
            }
        )
        fallback_target = f"{OPEN_METEO_GEOCODE_URL}?{fallback_query}"
        f_status, _, f_body = self._proxy_request(
            "api/nominatim-fallback",
            fallback_target,
            timeout=20,
        )
        if f_status != 200:
            return self._send_bytes(body, status=status, content_type=content_type)

        try:
            data = json.loads(f_body.decode("utf-8"))
            results = data.get("results", []) if isinstance(data, dict) else []
            transformed = []
            for item in results:
                if not isinstance(item, dict):
                    continue
                lat = item.get("latitude")
                lon = item.get("longitude")
                if lat is None or lon is None:
                    continue
                parts = [
                    item.get("name"),
                    item.get("admin4"),
                    item.get("admin3"),
                    item.get("admin2"),
                    item.get("admin1"),
                    item.get("country"),
                ]
                display_name = ", ".join([p for p in parts if p])
                transformed.append(
                    {
                        "display_name": display_name or query,
                        "lat": str(lat),
                        "lon": str(lon),
                        "address": {
                            "country_code": str(item.get("country_code", "")).lower(),
                        },
                    }
                )
            return self._send_json(transformed, status=200)
        except Exception as exc:
            print(f"[api/nominatim-fallback] transform_failed err={exc}")
            return self._send_bytes(body, status=status, content_type=content_type)

    def _handle_osrm(self, parsed):
        path = parsed.path[len("/api/osrm") :]
        if not path:
            return self._send_json({"error": "missing osrm path"}, status=400)
        target = f"{OSRM_BASE_URL}{path}"
        if parsed.query:
            target = f"{target}?{parsed.query}"
        status, content_type, body = self._proxy_request("api/osrm", target, timeout=30)
        return self._send_bytes(body, status=status, content_type=content_type)

    def _handle_overpass(self):
        content_length = int(self.headers.get("Content-Length", "0") or "0")
        body = self.rfile.read(content_length) if content_length > 0 else b""
        if not body:
            return self._send_json({"error": "empty request body"}, status=400)

        status, content_type, payload = self._proxy_request(
            "api/overpass",
            OVERPASS_URL,
            method="POST",
            body=body,
            headers={
                "Content-Type": self.headers.get("Content-Type", "application/x-www-form-urlencoded"),
                "Referer": "https://overpass-api.de/",
            },
            timeout=95,
        )
        return self._send_bytes(payload, status=status, content_type=content_type)

    def _parse_tile_xyz(self, parsed, prefix):
        suffix = parsed.path[len(prefix) :].strip("/")
        parts = suffix.split("/")
        if len(parts) != 3:
            return None
        z, x, y_part = parts
        y = y_part[:-4] if y_part.endswith(".png") else y_part
        if not (z.isdigit() and x.isdigit() and y.isdigit()):
            return None
        zi, xi, yi = int(z), int(x), int(y)
        if zi < 0 or zi > 22 or xi < 0 or yi < 0:
            return None
        return zi, xi, yi

    def _handle_tile_proxy(self, parsed, provider):
        if provider == "osm":
            prefix = "/api/tiles/osm/"
            tpl = OSM_TILE_TEMPLATE
            referer = "https://www.openstreetmap.org/"
        elif provider == "carto":
            prefix = "/api/tiles/carto/"
            tpl = CARTO_TILE_TEMPLATE
            referer = "https://carto.com/"
        else:
            return self._send_json({"error": "unknown tile provider"}, status=400)

        xyz = self._parse_tile_xyz(parsed, prefix)
        if not xyz:
            return self._send_json({"error": "invalid tile path"}, status=400)
        z, x, y = xyz
        sub = "abc"[(x + y + z) % 3]
        target = tpl.format(s=sub, z=z, x=x, y=y)

        status, content_type, body = self._proxy_request(
            f"api/tile-{provider}",
            target,
            headers={"Referer": referer},
            timeout=20,
        )
        return self._send_bytes(body, status=status, content_type=content_type, cache_control="public, max-age=86400")

    def do_OPTIONS(self):
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/"):
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(404)
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/geo":
            return self._handle_geo(parsed)
        if parsed.path == "/api/nominatim/search":
            return self._handle_nominatim(parsed)
        if parsed.path.startswith("/api/tiles/osm/"):
            return self._handle_tile_proxy(parsed, "osm")
        if parsed.path.startswith("/api/tiles/carto/"):
            return self._handle_tile_proxy(parsed, "carto")
        if parsed.path.startswith("/api/osrm/"):
            return self._handle_osrm(parsed)
        return super().do_GET()

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/overpass":
            return self._handle_overpass()
        return self._send_json({"error": "not found"}, status=404)


def main():
    parser = argparse.ArgumentParser(description="Drive Escape local server for LazyCat")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()

    handler = partial(DriveEscapeHandler, directory=str(ROOT))
    server = ThreadingHTTPServer((args.host, args.port), handler)
    print(f"Drive Escape server started on http://{args.host}:{args.port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
