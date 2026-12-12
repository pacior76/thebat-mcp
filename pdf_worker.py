"""Jednorazowy odczyt strony PDF z wejścia standardowego. Bez otwierania pliku w GUI."""
import io
import json
import logging
import os
import sys


def memory_limit():
    if os.name == "nt":
        import win32api
        import win32job
        job = win32job.CreateJobObject(None, "")
        kind = win32job.JobObjectExtendedLimitInformation
        info = win32job.QueryInformationJobObject(job, kind)
        info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_PROCESS_MEMORY
        info["ProcessMemoryLimit"] = 512 * 1024 * 1024
        win32job.SetInformationJobObject(job, kind, info)
        win32job.AssignProcessToJobObject(job, win32api.GetCurrentProcess())
        return job
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (512 * 1024**2, 512 * 1024**2))


def extract():
    from pypdf import PdfReader
    page, offset = map(int, sys.argv[1:])
    data = sys.stdin.buffer.read(16 * 1024**2 + 1)
    if len(data) > 16 * 1024**2 or not data.startswith(b"%PDF-"):
        return {"error": "invalid"}
    reader = PdfReader(io.BytesIO(data), strict=False)
    if reader.is_encrypted:
        return {"error": "locked"}
    count = len(reader.pages)
    if not 1 <= page <= count:
        return {"error": "page", "pages": count}
    text = (reader.pages[page-1].extract_text() or "").replace("\0", "").strip()
    if not 0 <= offset <= len(text):
        return {"error": "offset"}
    end = offset + 12000
    return dict(page=page, pages=count, text=text[offset:end], offset=offset,
                next_offset=end if end < len(text) else None,
                has_text=bool(text))


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        job_handle = memory_limit()
    except Exception:
        result = {"error": "limit"}
    else:
        try:
            result = extract()
        except MemoryError:
            result = {"error": "memory"}
        except Exception:
            result = {"error": "invalid"}
    print(json.dumps(result, ensure_ascii=True))
