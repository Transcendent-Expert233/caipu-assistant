"""Claim only the exact SPE produced by a completed LightField project acquisition.

After SDK readback rotates the basename away, bind the atomic, non-overwriting
rename to the same OS file object used for the final content verification.
No vendor call, movement, path deletion or directory scan is performed here.
"""
import ctypes
import hashlib
import os
import stat
import time
from pathlib import Path
from uuid import uuid4


def identity(st):
    if not stat.S_ISREG(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x400:
        raise ValueError("不是普通的 SPE 文件。")
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def digest(stream):
    h=hashlib.sha256()
    for chunk in iter(lambda:stream.read(1024*1024), b""):
        h.update(chunk)
    return h.digest()


def fingerprint(path):
    with path.open("rb") as fp:
        token=identity(os.fstat(fp.fileno()))
        content=digest(fp)
        if token != identity(os.fstat(fp.fileno())) or token != identity(path.stat()):
            raise RuntimeError("SPE 在核查过程中变化，未认领。")
    return token,content


def claim(path, before, ensure_ours):
    from ctypes import wintypes as W
    import msvcrt
    if os.name!="nt":
        raise RuntimeError("此硬件路径需要 Windows 文件身份核验。")
    k=ctypes.WinDLL("kernel32",use_last_error=True)
    op=k.CreateFileW;op.argtypes=[W.LPCWSTR,W.DWORD,W.DWORD,W.LPVOID,W.DWORD,W.DWORD,W.HANDLE];op.restype=W.HANDLE
    ren=k.SetFileInformationByHandle;ren.argtypes=[W.HANDLE,ctypes.c_int,W.LPVOID,W.DWORD];ren.restype=W.BOOL
    close=k.CloseHandle;close.argtypes=[W.HANDLE];close.restype=W.BOOL
    ensure_ours()
    # DELETE + read access, share-read only, OPEN_EXISTING, OPEN_REPARSE_POINT.
    # If a writer still owns the handle we never move the pathname on trust.
    handle=op(str(path),0x80010000,1,None,3,0x00200000,None)
    if handle==ctypes.c_void_p(-1).value:raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd=msvcrt.open_osfhandle(handle,os.O_RDONLY|os.O_BINARY)
    except BaseException:
        close(handle);raise
    with os.fdopen(fd,"rb") as fp:
        if identity(os.fstat(fd))!=before[0] or digest(fp)!=before[1]:
            raise RuntimeError("SPE 文件身份或内容变化，原文件保留，不登记。")
        dest=path.with_name("completed-"+uuid4().hex+".spe")
        name=str(dest.absolute()).encode("utf-16-le")
        class Rename(ctypes.Structure):
            _fields_=[("ReplaceIfExists",W.DWORD),("RootDirectory",W.HANDLE),
                      ("FileNameLength",W.DWORD),("FileName",ctypes.c_wchar*1)]
        buf=ctypes.create_string_buffer(Rename.FileName.offset+len(name)+2)
        req=ctypes.cast(buf,ctypes.POINTER(Rename)).contents
        req.ReplaceIfExists=0;req.RootDirectory=None;req.FileNameLength=len(name)
        ctypes.memmove(ctypes.addressof(buf)+Rename.FileName.offset,name,len(name))
        ensure_ours()
        if not ren(handle,3,buf,len(buf)):raise ctypes.WinError(ctypes.get_last_error())
        # If an extra event arrived during the single kernel call, leave the known
        # object under its unique private name for review; don't publish it or try
        # to overwrite a newly created manual file with an undo rename.
        ensure_ours()
    return dest
