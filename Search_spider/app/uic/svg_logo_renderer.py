"""Convert API-uploaded SVG logos in a bounded, offline renderer process."""

import os
from pathlib import PurePosixPath
import subprocess
import sys

from .institution_media_service import MAX_MEDIA_BYTES
from .service import UICError


def convert_logo_svg(filename, content):
    prefix = content[:4096].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if not (filename.lower().endswith(".svg") or prefix.startswith((b"<svg", b"<?xml", b"<!doctype", b"<!--"))):
        return filename, content
    env = {"PYTHONPATH": os.environ.get("PYTHONPATH", ""), "LANG": "C.UTF-8"}
    if os.name == "nt":
        import site

        env["SystemRoot"] = os.environ["SystemRoot"]
        if site.ENABLE_USER_SITE:
            env["PYTHONUSERBASE"] = site.getuserbase()
        else:
            env["PYTHONNOUSERSITE"] = "1"
    try:
        result = subprocess.run(
            [sys.executable, "-B", "-m", "app.uic.svg_logo_renderer"],
            input=content, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=8, check=False,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise UICError(status=400, code="INVALID_INSTITUTION_MEDIA", message="SVG Logo 转换超时") from exc
    if result.returncode == 3:
        raise UICError(status=503, code="SVG_RENDERER_UNAVAILABLE", message="SVG 转换服务不可用")
    if result.returncode or not result.stdout.startswith(b"\x89PNG\r\n\x1a\n"):
        raise UICError(status=400, code="INVALID_INSTITUTION_MEDIA", message="SVG Logo 无法转为 PNG")
    if len(result.stdout) > MAX_MEDIA_BYTES:
        raise UICError(status=413, code="INSTITUTION_MEDIA_TOO_LARGE", message="SVG 转换后的 PNG 不能超过 5 MiB")
    return PurePosixPath(filename).with_suffix(".png").name, result.stdout


def main():
    # Conversion runs separately from the ReconFlow worker. Cap CPU, memory, source
    # bytes and output pixels before invoking the native renderer.
    import math
    import re
    try:
        from defusedxml.ElementTree import fromstring
        if os.name == "nt":
            import uuid
            import win32api
            import win32job
            import resvg_py

            job = win32job.CreateJobObject(None, "uic-svg-" + uuid.uuid4().hex)
            limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
            limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_PROCESS_MEMORY
            limits["ProcessMemoryLimit"] = 512 * 1024 * 1024
            win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)
            win32job.AssignProcessToJobObject(job, win32api.GetCurrentProcess())
        else:
            import resource
            import cairosvg

            resource.setrlimit(resource.RLIMIT_CPU, (5, 5))
            resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024, 512 * 1024 * 1024))
    except (ImportError, OSError):
        return 3

    content = sys.stdin.buffer.read(MAX_MEDIA_BYTES + 1)
    if len(content) > MAX_MEDIA_BYTES:
        return 2
    root = fromstring(content, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    if root.tag not in ("svg", "{http://www.w3.org/2000/svg}svg"):
        return 2

    view_box = re.split(r"[\s,]+", root.get("viewBox", "").strip())
    view_width, view_height = map(float, view_box[2:]) if len(view_box) == 4 else (0, 0)
    units = {"": 1, "px": 1, "pt": 96 / 72, "pc": 16, "in": 96, "cm": 96 / 2.54,
             "mm": 96 / 25.4, "q": 96 / 101.6, "em": 16, "ex": 8}

    def pixels(name, fallback):
        match = re.fullmatch(r"\s*(\d+(?:\.\d*)?|\.\d+)\s*([a-z]*)\s*", root.get(name, ""))
        return float(match[1]) * units[match[2]] if match and match[2] in units else fallback

    width = pixels("width", view_width or 300)
    height = pixels("height", view_height or 150)
    if not all(math.isfinite(value) and value > 0 for value in (width, height)):
        return 2
    scale = min(1, 4096 / max(width, height))
    out_width, out_height = max(1, round(width * scale)), max(1, round(height * scale))
    if os.name == "nt":
        from xml.etree.ElementTree import tostring

        # Render only the supplied SVG and its embedded raster images.
        for node in root.iter():
            node.attrib.pop("{http://www.w3.org/XML/1998/namespace}base", None)
            for key in ("href", "{http://www.w3.org/1999/xlink}href"):
                if key in node.attrib and not node.attrib[key].strip().lower().startswith(
                    ("#", "data:image/png;", "data:image/jpeg;", "data:image/webp;")
                ):
                    del node.attrib[key]
        png = resvg_py.svg_to_bytes(svg_string=tostring(root, encoding="unicode"), width=out_width, height=out_height)
    else:
        png = cairosvg.svg2png(bytestring=content, unsafe=False, parent_width=width, parent_height=height,
                               output_width=out_width, output_height=out_height)
    sys.stdout.buffer.write(png if len(png) <= MAX_MEDIA_BYTES else png[:MAX_MEDIA_BYTES + 1])
    return 0


if __name__ == "__main__":
    try:
        status = main()
    except Exception:
        status = 2
    raise SystemExit(status)
