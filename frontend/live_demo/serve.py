#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""演示站静态服务器：支持 HTTP Range（MP4 跳转 / 拖动必需），纯标准库。

监听 $PORT，绑定 0.0.0.0，服务本文件所在目录。
"""
import os
import re
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def _serve_range(self):
        rng = self.headers.get("Range")
        if not rng:
            return False
        m = re.match(r"bytes=(\d*)-(\d*)", rng.strip())
        if not m:
            return False
        path = self.translate_path(self.path.split("?", 1)[0])
        if not os.path.isfile(path):
            return False
        size = os.path.getsize(path)
        try:
            start = int(m.group(1)) if m.group(1) else 0
        except ValueError:
            start = 0
        try:
            end = int(m.group(2)) if m.group(2) else size - 1
        except ValueError:
            end = size - 1
        if start >= size:
            self.send_response(416)
            self.send_header("Content-Range", "bytes */%d" % size)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return True
        end = min(end, size - 1)
        length = end - start + 1
        self._range_served = True
        self.send_response(206)
        self.send_header("Content-Type", self.guess_type(path))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.send_header("Content-Length", str(length))
        self.end_headers()
        with open(path, "rb") as f:
            f.seek(start)
            left = length
            while left > 0:
                chunk = f.read(min(65536, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)
        return True

    def do_GET(self):
        if not self._serve_range():
            super().do_GET()

    def do_HEAD(self):
        if not self._serve_range():
            super().do_HEAD()

    def end_headers(self):
        if not getattr(self, "_range_served", False):
            self.send_header("Accept-Ranges", "bytes")
        super().end_headers()

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "3000"))
    print("PagePal live demo serving %s on 0.0.0.0:%d" % (ROOT, port), flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
