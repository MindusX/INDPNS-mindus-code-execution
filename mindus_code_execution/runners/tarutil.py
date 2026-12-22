import io
import tarfile


def empty_tar() -> bytes:
    b = io.BytesIO()
    tarfile.open(fileobj=b, mode="w").close()
    return b.getvalue()


def append_to_tar(tar_bytes: bytes, extra: dict) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=io.BytesIO(tar_bytes or empty_tar()), mode="r:") as src, \
            tarfile.open(fileobj=out, mode="w", format=tarfile.PAX_FORMAT) as dst:
        for m in src.getmembers():
            if not (m.isfile() or m.isdir()):
                continue                      # jamais de lien, de périphérique ni de fifo
            dst.addfile(m, src.extractfile(m) if m.isfile() else None)
        for name, data in extra.items():
            ti = tarfile.TarInfo(name); ti.size = len(data); ti.mode = 0o644
            dst.addfile(ti, io.BytesIO(data))
    return out.getvalue()


def validate_tar(tar_bytes: bytes, max_total: int, max_members: int = 25000) -> None:
    """Refuse toute archive qui contiendrait autre chose que des fichiers et dossiers réguliers aux chemins sûrs."""
    import posixpath
    total = 0
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:") as t:
        n = 0
        for m in t:
            n += 1
            if n > max_members:
                raise ValueError("trop d'entrées")
            if not (m.isfile() or m.isdir()):
                raise ValueError(f"type d'entrée interdit : {m.name!r}")
            nm = m.name
            if nm.startswith("/") or ".." in nm.split("/") or "\\" in nm or posixpath.normpath(nm) != nm.rstrip("/"):
                raise ValueError(f"chemin interdit : {nm!r}")
            total += m.size
            if total > max_total:
                raise ValueError("archive trop volumineuse")
