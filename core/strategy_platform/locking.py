"""OS-owned worker lock: released even if a process crashes."""
from contextlib import contextmanager
import os


@contextmanager
def worker_lock(root):
    root.mkdir(parents=True,exist_ok=True)
    with (root/'worker.lock').open('a+b') as stream:
        if stream.tell()==0:
            stream.write(b'0');stream.flush()
        stream.seek(0)
        try:
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(stream,fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise ValueError('已有平台计算任务在执行，请等待完成后重试') from error
        try:
            yield
        finally:
            stream.seek(0)
            if os.name=='nt':
                msvcrt.locking(stream.fileno(),msvcrt.LK_UNLCK,1)
            else:
                fcntl.flock(stream,fcntl.LOCK_UN)
