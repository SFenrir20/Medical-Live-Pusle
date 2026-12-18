"""Validate outgoing files before saving or handing them to WhatsApp Cloud."""
import hashlib
import io
import re
import warnings
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException, UploadFile
from PIL import Image
from starlette.concurrency import run_in_threadpool

MB = 1024 * 1024
FORMATS = {
    '.jpg': ('image', 'image/jpeg'), '.jpeg': ('image', 'image/jpeg'),
    '.png': ('image', 'image/png'), '.webp': ('image', 'image/webp'),
    '.mp4': ('video', 'video/mp4'), '.pdf': ('document', 'application/pdf'),
    '.mp3': ('audio', 'audio/mpeg'), '.m4a': ('audio', 'audio/mp4'),
    '.ogg': ('audio', 'audio/ogg'), '.opus': ('audio', 'audio/ogg'),
    '.aac': ('audio', 'audio/aac'), '.amr': ('audio', 'audio/amr'),
}


@dataclass(frozen=True)
class Attachment:
    kind: str
    mime: str
    name: str
    data: bytes
    digest: str


def matches(data: bytes, mime: str) -> bool:
    if mime.startswith('image/'):
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('error', Image.DecompressionBombWarning)
                with Image.open(io.BytesIO(data), formats=['JPEG', 'PNG', 'WEBP']) as image:
                    if (Image.MIME.get(image.format) != mime or image.width * image.height > 40_000_000
                            or getattr(image, 'is_animated', False)):
                        return False
                    image.verify()
                    return True
        except (ValueError, SyntaxError, OSError, Image.DecompressionBombError, Image.DecompressionBombWarning):
            return False
    if mime == 'application/pdf':
        return data.startswith(b'%PDF-') and b'%%EOF' in data[-1024:]
    if mime in ('video/mp4', 'audio/mp4'):
        if data[4:8] != b'ftyp' or b'moov' not in data or b'mdat' not in data:
            return False
        if mime == 'audio/mp4':
            return b'mp4a' in data and b'vide' not in data
        return (b'avc1' in data or b'avc3' in data) and (b'soun' not in data or b'mp4a' in data)
    if mime == 'audio/ogg':
        # OpusHead stores the channel count immediately after the version.
        head = data.find(b'OpusHead', 0, 512)
        return data.startswith(b'OggS') and head > 0 and data[head + 9:head + 10] == b'\x01'
    if mime == 'audio/amr':
        return data.startswith(b'#!AMR\n')
    if mime == 'audio/aac':
        return data[0] == 0xff and data[1] & 0xf6 == 0xf0
    if mime == 'audio/mpeg':
        return data.startswith(b'ID3') or (data[0] == 0xff and data[1] & 0xe6 == 0xe2)
    return False


async def read(file: UploadFile, caption: str) -> Attachment:
    name = re.sub(r'[\x00-\x1f\x7f/\\"]', '_', file.filename or '')[-120:]
    fmt = FORMATS.get(Path(name).suffix.lower())
    if not fmt:
        raise HTTPException(422, 'Elige una imagen JPG, PNG o WebP, un video MP4, un audio o un PDF.')
    kind, mime = fmt
    limit = 5 if kind == 'image' else 16
    if caption and kind == 'audio':
        raise HTTPException(422, 'Envía el audio y el texto en mensajes separados.')
    if len(caption) > 1024:
        raise HTTPException(422, 'El texto del archivo admite hasta 1024 caracteres.')
    data = await file.read(limit * MB + 1)
    if len(data) > limit * MB:
        raise HTTPException(413, f'El archivo supera los {limit} MB.')
    if len(data) < 12 or not await run_in_threadpool(matches, data, mime):
        raise HTTPException(422, 'Archivo no válido. Usa MP4 con H.264 y AAC para video u OGG Opus mono para audio OGG.')
    return Attachment(kind, mime, name, data, hashlib.sha256(data).hexdigest())
