import asyncio
import io
import mimetypes
import random
from pathlib import Path
from urllib.parse import urlsplit

from curl_cffi import CurlMime
from curl_cffi.requests import AsyncSession
from pydantic import ConfigDict, validate_call

from .logger import logger
from ..constants import Endpoint, Headers


def _generate_random_name(extension: str = ".txt") -> str:
    """
    Generate a random filename using a large integer for better performance.
    """

    return f"input_{random.randint(1000000, 9999999)}{extension}"


def _stream_name(file: object) -> str | None:
    """
    CanvasHub patch: an in-memory stream may carry a `name` (e.g. "reference.png").
    Use only its basename so Google receives the real image extension/MIME instead
    of a random ".txt" text attachment, which the model cannot read as an image.
    """

    name = getattr(file, "name", None)
    if isinstance(name, str) and name.strip():
        return Path(name).name or None
    return None


def _is_trusted_upload_url(url: str) -> bool:
    if not isinstance(url, str) or not url or len(url) > 8192 or any(c.isspace() for c in url):
        return False
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    allowed_host = (
        host == "google.com"
        or host.endswith(".google.com")
        or host == "googleapis.com"
        or host.endswith(".googleapis.com")
    )
    return (
        parsed.scheme == "https"
        and allowed_host
        and not parsed.username
        and not parsed.password
        and parsed.port in (None, 443)
    )


def _header_ci(headers, key: str) -> str:
    if not headers:
        return ""
    try:
        val = headers.get(key)
        if val:
            return str(val)
    except Exception:
        pass
    target = key.lower()
    for k, v in dict(headers).items():
        if str(k).lower() == target:
            return str(v)
    return ""


async def _upload_resumable(
    file_content: bytes,
    filename: str,
    content_type: str,
    client: AsyncSession,
    push_id: str,
    client_pctx: str,
    authuser: int,
    verbose: bool = False,
) -> str:
    clean_name = str(filename or "upload.bin").replace("\r", "").replace("\n", "").strip() or "upload.bin"
    base_headers = {
        **Headers.REFERER.value,
        **Headers.UPLOAD.value,
        "Push-ID": push_id,
        "Accept": "*/*",
        "Sec-Fetch-Site": "same-site",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Dest": "empty",
    }
    if client_pctx:
        base_headers["X-Client-Pctx"] = client_pctx

    start_headers = {
        **base_headers,
        "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
        "X-Goog-Upload-Command": "start",
        "X-Goog-Upload-Protocol": "resumable",
        "X-Goog-Upload-Header-Content-Length": str(len(file_content)),
        "X-Goog-Upload-Header-Content-Type": content_type,
    }
    start_kwargs = {
        "headers": start_headers,
        "data": f"File name: {clean_name}".encode("utf-8"),
        "allow_redirects": True,
    }
    if authuser > 0:
        start_kwargs["params"] = {"authuser": authuser}
    start_resp = await client.post(url=Endpoint.UPLOAD_RESUMABLE, **start_kwargs)
    if start_resp.status_code != 200:
        raise ValueError(f"resumable upload start failed with HTTP {start_resp.status_code}")
    put_url = _header_ci(getattr(start_resp, "headers", None), "x-goog-upload-url").strip()
    if not _is_trusted_upload_url(put_url):
        raise ValueError("resumable upload missing or untrusted x-goog-upload-url")

    up_headers = {
        **base_headers,
        "Content-Type": content_type,
        "X-Goog-Upload-Command": "upload, finalize",
        "X-Goog-Upload-Offset": "0",
    }
    fin_resp = await client.post(
        url=put_url,
        headers=up_headers,
        data=file_content,
        allow_redirects=True,
    )
    if verbose:
        logger.debug(
            f"HTTP Request: POST {Endpoint.UPLOAD_RESUMABLE} [{fin_resp.status_code}]"
        )
    fin_resp.raise_for_status()
    ref = str(fin_resp.text or "").strip()
    if not ref.startswith("/"):
        raise ValueError("resumable upload returned invalid reference")
    return ref


@validate_call(config=ConfigDict(arbitrary_types_allowed=True))
async def upload_file(
    file: str | Path | bytes | io.BytesIO,
    client: AsyncSession,
    push_id: str,
    filename: str | None = None,
    verbose: bool = False,
    authuser: int = 0,
    client_pctx: str = "",
) -> str:
    """
    Upload a file to Google's server and return its identifier.

    Parameters
    ----------
    file : `str` | `Path` | `bytes` | `io.BytesIO`
        Path to the file or file content to be uploaded.
    client: `curl_cffi.requests.AsyncSession`
        Shared async session to use for upload.
    push_id: `str`
        Push-ID header.
    filename: `str`, optional
        Name of the file to be uploaded. Required if file is bytes or BytesIO.
    verbose: `bool`, optional
        If `True`, will print more infomation in logs.

    Returns
    -------
    `str`
        Identifier of the uploaded file.
        E.g. "/contrib_service/ttl_1d/1709764705i7wdlyx3mdzndme3a767pluckv4flj"

    Raises
    ------
    `curl_cffi.requests.exceptions.HTTPError`
        If the upload request failed.
    """

    if isinstance(file, (str, Path)):
        file_path = Path(file)
        if not file_path.is_file():
            raise ValueError(f"{file_path} is not a valid file.")
        if not filename:
            filename = file_path.name
        file_content = file_path.read_bytes()
    elif isinstance(file, io.BytesIO):
        file_content = file.getvalue()
        if not filename:
            filename = _stream_name(file) or _generate_random_name()
    elif isinstance(file, bytes):
        file_content = file
        if not filename:
            filename = _generate_random_name()
    else:
        raise ValueError(f"Unsupported file type: {type(file)}")

    content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"

    if client_pctx:
        try:
            return await _upload_resumable(
                file_content=file_content,
                filename=filename,
                content_type=content_type,
                client=client,
                push_id=push_id,
                client_pctx=client_pctx,
                authuser=authuser,
                verbose=verbose,
            )
        except asyncio.CancelledError:
            raise
        except Exception as error:
            if verbose:
                logger.debug(
                    f"Resumable upload failed ({type(error).__name__}), falling back to multipart upload."
                )

    mime_part = CurlMime()
    mime_part.addpart(
        name="file",
        content_type=content_type,
        filename=filename,
        data=file_content,
    )

    try:
        request_headers = {
            **Headers.REFERER.value,
            **Headers.UPLOAD.value,
            "Push-ID": push_id,
            "X-Goog-AuthUser": str(authuser),
        }

        response = await client.post(
            url=Endpoint.UPLOAD,
            params={'authuser': authuser},
            headers=request_headers,
            multipart=mime_part,
            allow_redirects=True,
        )
        if verbose:
            logger.debug(
                f"HTTP Request: POST {Endpoint.UPLOAD} [{response.status_code}]"
            )
        response.raise_for_status()
        text = str(response.text or "")
        if text.lstrip().lower().startswith(("<html", "<!doctype")):
            raise ValueError("upload returned HTML instead of reference path")
        return text
    finally:
        mime_part.close()


def build_file_entry(url: str, file: str | Path | bytes | io.BytesIO) -> list:
    """Build Gemini Web native 9-element attachment descriptor."""
    name = parse_file_name(file)
    mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    if mime.startswith("image/"):
        kind = 1
    elif mime.startswith("video/"):
        kind = 2
    elif mime.startswith("audio/"):
        kind = 4
    else:
        kind = 3
    return [[url, kind, None, mime], name, None, None, None, None, None, None, [0]]


def parse_file_name(file: str | Path | bytes | io.BytesIO) -> str:
    """
    Parse the file name from the given path or generate a random one for in-memory data.

    Parameters
    ----------
    file : `str` | `Path` | `bytes` | `io.BytesIO`
        Path to the file or file content.

    Returns
    -------
    `str`
        File name with extension.
    """

    if isinstance(file, (str, Path)):
        file = Path(file)
        if not file.is_file():
            raise ValueError(f"{file} is not a valid file.")
        return file.name

    if isinstance(file, io.BytesIO):
        return _stream_name(file) or _generate_random_name()
    return _generate_random_name()

