"""Append a deterministic, synthetic-only proof layer to the pinned candidate."""
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import sys

HERE = Path(__file__).resolve().parent
ART = Path(sys.argv[2]).resolve()
SOURCE = Path(sys.argv[1]).resolve()
CANDIDATE_DIGEST = "sha256:8439c35fb58ad311d4499364d148a5f554f866ef034eaeb60f948dbff8b03036"
BASE_DIGEST = "sha256:cc0c15668ed0d63225a5c8751f37028e82d11b7948ff46288d59e97c8b465659"
LAYER_MEDIA = "application/vnd.oci.image.layer.v1.tar+gzip"

def digest(payload):
    return "sha256:" + hashlib.sha256(payload).hexdigest()

def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()

def blobpath(root, key):
    name, value = key.split(":")
    return root / "blobs" / name / value

def read(root, key):
    data = blobpath(root, key).read_bytes()
    assert digest(data) == key
    return data

def save(data, media_type):
    key = digest(data)
    blobpath(ART, key).write_bytes(data)
    return dict(mediaType=media_type, digest=key, size=len(data))

def install():
    (ART / "blobs/sha256").mkdir(parents=True, exist_ok=True)
    m = json.loads(read(SOURCE, CANDIDATE_DIGEST))
    base_bytes = (HERE / "base-manifest.json").read_bytes()
    assert digest(base_bytes) == BASE_DIGEST
    base = json.loads(base_bytes)
    assert m["layers"][:-1] == base["layers"]
    for descriptor in m["layers"] + [m["config"]]:
        key = descriptor["digest"]
        assert len(read(SOURCE, key)) == descriptor["size"]
        p = blobpath(ART, key)
        if not p.exists():
            import shutil
            shutil.copyfile(blobpath(SOURCE, key), p)
        assert p.stat().st_size == descriptor["size"]
    config = json.loads(read(SOURCE, m["config"]["digest"]))
    assert config["config"]["User"] == "10001:10001"
    capsule = (HERE / "capsule.py").read_bytes()
    assert digest(capsule) == "sha256:4188dad4402b3bc10a868011716f9616f1b8a60767c2dc61a4563427b26b5457"
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as layer:
        member = tarfile.TarInfo("opt/amora/c1-altare-dual-canary.py")
        member.mode, member.size = 0o444, len(capsule)
        layer.addfile(member, io.BytesIO(capsule))
    delta = buf.getvalue()
    config["rootfs"]["diff_ids"].append(digest(delta))
    config.setdefault("history", []).append({"created_by": "C1 synthetic-only proof capsule"})
    config["config"]["Cmd"] = ["/opt/venv/bin/python", "-I", "/opt/amora/c1-altare-dual-canary.py"]
    config["config"].pop("ExposedPorts", None)
    config["config"].setdefault("Labels", {}).update({
        "io.amora.c1.mode": "synthetic-only",
        "io.amora.c1.base-digest": BASE_DIGEST,
        "io.amora.c1.candidate-digest": CANDIDATE_DIGEST,
    })
    m["layers"].append(save(gzip.compress(delta, mtime=0), LAYER_MEDIA))
    m["config"] = save(encode(config), m["config"]["mediaType"])
    desc = save(encode(m), "application/vnd.oci.image.manifest.v1+json")
    assert desc["digest"] == "sha256:03512f965139509d095a9592f56bcae4227ee30d084cc5027b41bdfcec2ca190"
    (ART / "oci-layout").write_bytes(encode({"imageLayoutVersion": "1.0.0"}))
    (ART / "index.json").write_bytes(encode({"schemaVersion": 2, "manifests": [{
        **desc, "annotations": {"org.opencontainers.image.ref.name": "c1-synthetic"},
        "platform": {"architecture": config["architecture"], "os": config["os"]},
    }]}))
    for descriptor in m["layers"] + [m["config"], desc]:
        assert len(read(ART, descriptor["digest"])) == descriptor["size"]
    print(json.dumps({"manifest": desc["digest"], "objects_sha256_verified": len(m["layers"]) + 2,
        "base_as_layer_prefix": True, "private_registry_push": False, "mode": "synthetic-only"}))

if __name__ == "__main__":
    install()
