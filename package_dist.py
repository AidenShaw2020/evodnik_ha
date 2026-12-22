"""Run with --update to add MIT to existing distribution ZIPs and renew hashes."""
from pathlib import Path
import hashlib
import sys
import zipfile

root = Path(__file__).resolve().parent
def normalize_eol(data):
    return data.replace(b"\r\n", b"\n")


license_data = normalize_eol((root / "LICENSE").read_bytes())
for source_dir in (root / "evodnik_gateway", root / "custom_components" / "evodnik_local"):
    if normalize_eol((source_dir / "LICENSE").read_bytes()) != license_data:
        raise ValueError(f"License mismatch in {source_dir}")
copy_rule = "COPY LICENSE /usr/share/licenses/evodnik_gateway/LICENSE"
if copy_rule not in (root / "evodnik_gateway" / "Dockerfile").read_text().splitlines():
    raise ValueError("Gateway image must include the MIT license")
dist = root / "dist"
update = sys.argv[1:] == ["--update"]
lines = []
for path in sorted(dist.glob("*.zip")):
    gateway = path.name.startswith("evodnik_gateway_addon_")
    folder = "evodnik_gateway/" if gateway else "custom_components/evodnik_local/"
    member = folder + "LICENSE"
    with zipfile.ZipFile(path, "a" if update else "r") as archive:
        archive.getinfo(folder + ("config.yaml" if gateway else "manifest.json"))
        if update and member not in archive.namelist():
            archive.writestr(zipfile.ZipInfo(member), license_data)
        if archive.namelist().count(member) != 1 or normalize_eol(archive.read(member)) != license_data or archive.testzip():
            raise ValueError(path)
    lines.append(hashlib.sha256(path.read_bytes()).hexdigest() + "  " + path.name)
if not lines:
    raise ValueError("Missing distribution archives")
sums = dist / "SHA256SUMS.txt"
if update:
    sums.write_bytes(("\n".join(lines) + "\n").encode())
if sums.read_text().splitlines() != lines:
    raise ValueError("Stale SHA256SUMS.txt")
