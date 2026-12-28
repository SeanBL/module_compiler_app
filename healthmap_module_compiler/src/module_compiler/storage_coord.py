"""OS-owned cross-process admission; interrupted work stays deletion-protected."""
from contextlib import contextmanager
from functools import wraps
import inspect
import os
import re
import json
from pathlib import Path
import secrets
import time
from .visual_matching import safe_path


def _lock(stream):
    stream.seek(0)
    if os.name == 'nt':
        import msvcrt
        msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
    else:
        import fcntl
        fcntl.flock(stream.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)


def _unlock(stream):
    stream.seek(0)
    if os.name == 'nt':
        import msvcrt
        msvcrt.locking(stream.fileno(),msvcrt.LK_UNLCK,1)
    else:
        import fcntl
        fcntl.flock(stream.fileno(),fcntl.LOCK_UN)


@contextmanager
def gate(root):
    root=Path(root).absolute();root.mkdir(parents=True,exist_ok=True)
    safe_path(root,root)
    state=root/'.storage';state.mkdir(exist_ok=True);safe_path(root,state)
    path=state/'coord.v2.lock'
    if path.exists():safe_path(root,path)
    stream=path.open('a+b')
    os.set_inheritable(stream.fileno(),False)
    deadline=time.monotonic()+5
    try:
        while True:
            try:_lock(stream);break
            except OSError:
                if time.monotonic()>=deadline:raise RuntimeError('Build storage is busy. Retry after the active operation completes.')
                time.sleep(.01)
        try:yield state
        finally:_unlock(stream)
    finally:stream.close()


def lease_status(root):
    """Probe OS ownership under gate. Unlocked does not mean safe to delete."""
    root=Path(root);directory=root/'.storage/leases'
    active=False;uncertain=False;interrupted=set()
    if (root/'.storage/coord.lock').exists():uncertain=True # Legacy protocol, never age-unlocked.
    if not directory.exists():return active,interrupted,uncertain
    safe_path(root,directory)
    for path in directory.iterdir():
        if not path.name.endswith('.lease2'):
            uncertain=True;continue
        try:
            safe_path(root,path)
            with path.open('r+b') as stream:
                try:_lock(stream)
                except OSError:active=True;continue
                try:
                    stream.seek(1)
                    data=json.loads(stream.read(16385))
                    if data.get('schema')!=2 or type(data.get('complete')) is not bool:raise ValueError()
                    if data['complete']:continue
                    build_id=data.get('build_id')
                    if not isinstance(build_id,str) or not re.fullmatch(r'[A-Za-z0-9_-]+',build_id):uncertain=True
                    else:interrupted.add(build_id)
                finally:_unlock(stream)
        except (OSError,ValueError,TypeError,AttributeError):uncertain=True
    return active,interrupted,uncertain


def touch(root, build_id):
    if not build_id:return
    try:
        path=safe_path(root,Path(root)/build_id/'build_storage.json')
        data=json.loads(path.read_text())
        if data.get('owner')=='healthmap-module-compiler' and data.get('build_id')==build_id:
            data['activity']=time.time()
            temporary=path.with_suffix('.'+secrets.token_hex(8)+'.tmp')
            temporary.write_text(json.dumps(data));temporary.replace(path)
    except (OSError,ValueError):pass


class Lease:
    def __init__(self,root,build_id=None):
        self.root=Path(root).absolute();self.build_id=build_id;self.closed=False
        with gate(self.root) as state:
            leases=state/'leases';leases.mkdir(exist_ok=True);safe_path(self.root,leases)
            self.path=leases/(secrets.token_hex(16)+'.lease2')
            self.stream=self.path.open('x+b')
            try:
                os.set_inheritable(self.stream.fileno(),False)
                self.stream.write(b'\0');self.stream.flush();_lock(self.stream)
                self._record(False)
            except Exception:self.stream.close();raise

    def _record(self,complete):
        self.stream.seek(1);self.stream.write(json.dumps(dict(schema=2,build_id=self.build_id,complete=complete)).encode())
        self.stream.truncate();self.stream.flush()

    def close(self,update=True):
        if self.closed or self.stream.closed:
            self.closed=True;return
        try:
            if update:touch(self.root,self.build_id)
            self._record(True)
        except (OSError,ValueError):pass # Keep incomplete evidence protective; never mask a primary error.
        finally:
            try:_unlock(self.stream)
            except (OSError,ValueError):pass
            finally:self.stream.close();self.closed=True
        try:self.path.unlink(missing_ok=True)
        except OSError:pass # Explicit completed record is harmless even if unlink fails.


def operation(fn):
    signature=inspect.signature(fn)
    @wraps(fn)
    def run(*args,**kwargs):
        values=signature.bind(*args,**kwargs).arguments
        build=values.get('build_dir') or values.get('build')
        root=values.get('builds_root') or (Path(build).parent if build else Path(values['output_path']).parent/'builds')
        lease=Lease(root,Path(build).name if build else values.get('build_id'))
        succeeded=False
        try:
            result=fn(*args,**kwargs);succeeded=True;return result
        finally:lease.close(update=succeeded)
    return run
