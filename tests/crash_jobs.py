"""Stand-ins for the file readers, run in the worker processes: a file with 'bomb' in its name kills its worker, the
way running out of memory does; 'stuck' never finishes."""
import os
import time

from app import dupes, scanner, zips

_file, _zip, _fp = scanner.process_file, zips.read_zip, dupes._fp_job


def _trip(path):
    if "bomb" in os.path.basename(path):
        os._exit(137)
    if "stuck" in os.path.basename(path):
        time.sleep(60)


def process_file(f, thumbs):
    _trip(f.path)
    return _file(f, thumbs)


def read_zip(path, *a):
    _trip(path)
    return _zip(path, *a)


def fp_job(path):
    _trip(path)
    return _fp(path)
