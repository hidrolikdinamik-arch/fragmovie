"""İnternetteki sayfanın (ör. Vercel) bu bilgisayardaki programı kullanma izni.

Tarayıcıda açık olan herhangi bir site 127.0.0.1'e istek atabilir. Bu yüzden yalnızca kullanıcının
programın kendi sayfasında onayladığı siteler kabul edilir.
"""

from __future__ import annotations

import html
import json
import re
import threading
from pathlib import Path

ORIGIN = re.compile(r"https://[a-z0-9.\-]+(:\d{1,5})?")


class AllowedSites:
    def __init__(self, file: Path):
        self._file = file
        self._lock = threading.Lock()
        try:
            self._sites = set(json.loads(file.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            self._sites = set()

    def __contains__(self, origin: str | None) -> bool:
        return origin in self._sites

    def add(self, origin: str) -> None:
        if not ORIGIN.fullmatch(origin):
            raise ValueError("Geçersiz site adresi.")
        with self._lock:
            self._sites.add(origin)
            self._file.parent.mkdir(parents=True, exist_ok=True)
            self._file.write_text(json.dumps(sorted(self._sites)), encoding="utf-8")


def permission_page(origin: str) -> str:
    if not ORIGIN.fullmatch(origin):
        raise ValueError("Geçersiz site adresi.")
    return PAGE.replace("{site}", html.escape(origin))


PAGE = """<!doctype html>
<html lang="tr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Siteye izin ver</title>
<style>:root{color-scheme:dark}body{background:#14171a;color:#e9ecee;font:16px/1.6 "Segoe UI",system-ui,sans-serif;max-width:560px;margin:12vh auto;padding:0 20px}
b{overflow-wrap:anywhere;color:#e8a33d}button{font:inherit;font-weight:600;background:#e8a33d;color:#1d1405;border:0;border-radius:7px;padding:10px 18px;cursor:pointer}</style></head>
<body><h1>Bu siteye izin verilsin mi?</h1>
<p><b id="site">{site}</b></p>
<p>İzin verirsen bu site, bilgisayarındaki CS2 Fragmovie programını kullanabilir: demo yükler, CS2'yi açıp kayıt
yapar, klipleri gösterir ve siler. Adresi tanımıyorsan izin verme, bu sekmeyi kapat.</p>
<button id="ok">İzin ver</button><p id="msg" role="status"></p>
<script>
document.getElementById('ok').onclick = async e => {
  e.target.disabled = true;
  const r = await fetch('/api/izin', {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({site: document.getElementById('site').textContent})}).catch(() => null);
  document.getElementById('msg').textContent = r && r.ok ? 'İzin verildi. Bu sekmeyi kapatıp siteye dönebilirsin.' : 'Olmadı, tekrar dene.';
  e.target.disabled = !!(r && r.ok);
};
</script></body></html>
"""
