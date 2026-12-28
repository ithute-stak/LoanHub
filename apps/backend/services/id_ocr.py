"""Single-use OCR processes, scoped to one validated image request."""
import io
import os
import subprocess
from contextlib import ExitStack, contextmanager


@contextmanager
def _engine(digits=False, dense=False):
    options = ["7", "-c", "tessedit_char_whitelist=0123456789"] if digits else ["6" if dense else "11"]
    with subprocess.Popen(
        ["tesseract", "stdin", "stdout", "--psm", *options],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env={**os.environ, "OMP_THREAD_LIMIT": "1"},
    ) as process:
        try:
            yield process
        finally:
            # Also reap unused processes on crop failure or timeout.
            if process.poll() is None:
                process.kill()


def _recognize(process, image):
    buf = io.BytesIO()
    image.save(buf, "PPM")
    out, _ = process.communicate(buf.getvalue(), timeout=6)
    if process.returncode:
        raise subprocess.CalledProcessError(process.returncode, process.args)
    return out.decode("utf8", "replace").strip()


def read(image, digits=False, *, dense=False):
    with _engine(digits, dense) as process:
        return _recognize(process, image)


@contextmanager
def start_pair():
    """Load the two guaranteed modes during deskew. Each accepts one crop."""
    with ExitStack() as stack:
        digits_engine = stack.enter_context(_engine(digits=True))
        text_engine = stack.enter_context(_engine())

        def read_once(image, digits=False):
            return _recognize(digits_engine if digits else text_engine, image)

        yield read_once
