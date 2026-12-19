"""Contracts for local, neutral assets used by the RPG table."""
from pathlib import Path
import re
from xml.etree import ElementTree

from fastapi import FastAPI
from fastapi.testclient import TestClient

from amora.web.routes import register_web_routes

ROOT = Path(__file__).resolve().parents[1]
MEDIA = ROOT / "web" / "rpg-media"
BACKDROPS = {
    *(f"{kind}-{variant:02d}" for kind in ("house", "bedroom", "forest") for variant in range(1, 6)),
    "house-interior", "bedroom-interior", "living-room", "forest-region", "town", "street",
}
AVATARS = {f"avatar-{name}" for name in ("amora", "king", "lucas", "julia", "lucia", "generic")}
NAMESPACE = "{http://www.w3.org/2000/svg}"
LOCAL_REF = re.compile(r"#[a-z][-a-z0-9]*", re.IGNORECASE)


def test_catalog_uses_local_unique_accessible_svg_only():
    files = sorted(MEDIA.glob("*.svg"))
    assert {path.stem for path in files} == BACKDROPS | AVATARS
    assert sum(path.stat().st_size for path in files) < 250_000
    silhouettes = set()
    for path in files:
        svg = ElementTree.parse(path).getroot()
        assert svg.tag == NAMESPACE + "svg"
        assert svg.get("viewBox") == ("0 0 960 540" if path.stem in BACKDROPS else "0 0 64 64")
        assert svg.findtext(NAMESPACE + "title")
        # Geometry must differ, not just names and palette values.
        silhouette = tuple(el.get("d") for el in svg.iter(NAMESPACE + "path"))
        assert silhouette and silhouette not in silhouettes
        silhouettes.add(silhouette)
        for el in svg.iter():
            assert el.tag.startswith(NAMESPACE)
            assert el.tag.removeprefix(NAMESPACE) in {
                "svg", "title", "defs", "linearGradient", "radialGradient", "stop",
                "g", "rect", "circle", "ellipse", "path",
            }
            for name, value in el.attrib.items():
                assert not name.lower().startswith("on") and "href" not in name.lower()
                for reference in re.findall(r"url\(([^)]*)\)", value, re.IGNORECASE):
                    assert LOCAL_REF.fullmatch(reference)


def test_all_rpg_media_reaches_browser_through_web_mount(monkeypatch):
    app = FastAPI()
    monkeypatch.setenv("AMORA_WEB_ROOT", str(ROOT / "web"))
    # Mount the real platform adapter; the stub voice and Core are not called for static media.
    register_web_routes(app, object(), lambda: None, voice=object())
    with TestClient(app) as client:
        for key in sorted(BACKDROPS | AVATARS):
            response = client.get(f"/web/rpg-media/{key}.svg")
            assert response.status_code == 200
            assert response.headers["content-type"].split(";")[0] == "image/svg+xml"
            assert response.content == (MEDIA / f"{key}.svg").read_bytes()
        assert client.get("/web/rpg-media/does-not-exist.svg").status_code == 404
