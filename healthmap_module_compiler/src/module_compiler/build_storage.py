"""Explicit reviewed cleanup of owned workspaces, under the root coordination gate."""
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import time
from .asset_resolution import linked
from .storage_coord import gate,lease_status
from .visual_matching import safe_path

DAYS=(7,14,30,60,90)
OWNER='healthmap-module-compiler'


def read(path):
    if path.stat().st_size>4*1024*1024:raise ValueError('Oversized metadata')
    return json.loads(path.read_text(encoding='utf-8'))


def retention(path):
    try:
        days=read(path)['days']
        if type(days) is not int or days not in DAYS:raise ValueError()
        return days
    except FileNotFoundError:return 7
    except (OSError,ValueError,KeyError,TypeError):raise ValueError('Storage settings need review; save a valid retention threshold.')


def save_retention(path,days):
    if days not in DAYS:raise ValueError('Choose a supported retention threshold.')
    path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_name(path.name+'.'+secrets.token_hex(8)+'.tmp')
    temporary.write_text(json.dumps(dict(days=days)));temporary.replace(path)


def measure(directory):
    size=count=0;latest=directory.stat().st_mtime;unsafe=False
    def inaccessible(error):raise error
    for folder,dirs,files in os.walk(directory,followlinks=False,onerror=inaccessible):
        for name in list(dirs):
            path=Path(folder)/name
            if linked(path):dirs.remove(name);unsafe=True
        for name in files:
            path=Path(folder)/name
            if linked(path):unsafe=True;continue
            info=path.stat();size+=info.st_size;count+=1;latest=max(latest,info.st_mtime)
    return size,count,latest,unsafe


def inventory(root,days,now=None):
    """Caller holds gate. Legacy ownership is never guessed or silently adopted."""
    root=Path(root).absolute();safe_path(root,root);now=time.time() if now is None else now
    active_at_start,interrupted,unknown_leases=lease_status(root)
    records={};uncertain=False
    for path in root.iterdir():
        if path.name=='.storage':continue
        if not path.is_dir() or linked(path):
            records[path.name]=dict(id=path.name,size=0,files=0,reason='Uncertain path',deps=set(),stamp=None);uncertain=True;continue
        deps=set();reason=None;size=count=0;stamp=None
        try:
            safe_path(root,path);size,count,latest,unsafe=measure(path)
            if unsafe:raise ValueError('Linked or unsafe contents')
            metadata=read(path/'build_storage.json') if (path/'build_storage.json').exists() else None
            if metadata is not None and not isinstance(metadata,dict):raise ValueError('Invalid ownership metadata')
            if (not metadata or metadata.get('owner')!=OWNER or metadata.get('schema')!=1
                    or metadata.get('build_id')!=path.name or metadata.get('root')!=str(root)
                    or not re.fullmatch(r'[A-Za-z0-9_-]+',path.name)):
                reason=reason or 'Legacy or unverified ownership'
            else:
                for field in ('created','activity'):
                    value=metadata[field]
                    if type(value) not in (int,float) or not 0<value<=now+300:raise ValueError('Invalid age')
                latest=max(latest,metadata['created'],metadata['activity'])
                stamp=[metadata['created'],metadata['activity'],latest,size,count]
                if latest>now-days*86400:reason=reason or 'Within retention threshold'
            for filename in ('image_selections.json','confirmed_corrections.json','selection_parent.json'):
                file=path/filename
                if not file.exists():continue
                data=read(file)
                if not isinstance(data,dict):raise ValueError('Invalid dependency metadata')
                origin=data.get('origin')
                if origin is None:raise ValueError('Missing dependency origin')
                if filename=='image_selections.json' and origin!=path.name:raise ValueError('Invalid selection owner')
                if origin is not None:
                    if not isinstance(origin,str) or not re.fullmatch(r'[A-Za-z0-9_-]+',origin):raise ValueError('Invalid origin')
                    if origin!=path.name:deps.add(origin)
                if filename=='image_selections.json':
                    if not isinstance(data['confirmed'],dict) or not isinstance(data['attempts'],dict):raise ValueError('Invalid selections')
                    if data['confirmed']:reason=reason or 'Pending confirmed corrections'
                    for child in data['attempts'].values():
                        if not isinstance(child,str) or not re.fullmatch(r'[A-Za-z0-9_-]+',child):raise ValueError('Invalid child')
                        deps.add(child)
                if filename=='confirmed_corrections.json':
                    if not isinstance(data['corrections'],dict) or not origin:raise ValueError('Invalid corrections')
                    for correction in data['corrections'].values():
                        parent=correction.get('origin_build',origin)
                        if not isinstance(parent,str) or not re.fullmatch(r'[A-Za-z0-9_-]+',parent):raise ValueError('Invalid correction origin')
                        deps.add(parent)
            if any(p.name.endswith('.lock') or p.name.startswith('.pending-') for p in path.rglob('*')):
                reason=reason or 'Lock or incomplete operation; review required'
        except (OSError,ValueError,KeyError,TypeError):
            reason='Uncertain metadata or inaccessible files';uncertain=True
        records[path.name]=dict(id=path.name,size=size,files=count,reason=reason,deps=deps,stamp=stamp)
    active_at_end,interrupted_end,unknown_end=lease_status(root)
    active=active_at_start or active_at_end
    interrupted |= interrupted_end
    uncertain=uncertain or unknown_leases or unknown_end
    trash=root/'.storage/trash'
    if trash.exists():
        safe_path(root,trash)
        if any(trash.iterdir()):uncertain=True
    for key in interrupted:
        if key in records:records[key]['reason']='Interrupted operation; inspect or retry before cleanup'
        else:uncertain=True
    protected={key for key,r in records.items() if r['reason']}
    if active or uncertain:
        for r in records.values():r['reason']=r['reason'] or ('Active or unresolved operation lease' if active else 'Unresolved storage state; inspect interrupted work before cleanup')
        protected=set(records)
    # Surviving records protect everything they reference, transitively.
    changed=True
    while changed:
        changed=False
        for key in list(protected):
            for dep in records[key]['deps']:
                if dep in records and dep not in protected:
                    records[dep]['reason']='Required by a retained build';protected.add(dep);changed=True
    for r in records.values():
        if any(dep not in records for dep in r['deps']):r['reason']=r['reason'] or 'Missing dependency; review required'
    # Propagate newly uncertain missing-dependency survivors as well.
    again=True
    while again:
        again=False
        for r in records.values():
            if r['reason']:
                for dep in r['deps']:
                    if dep in records and not records[dep]['reason']:
                        records[dep]['reason']='Required by a retained build';again=True
    eligible=[r for r in records.values() if not r['reason']]
    overhead,overfiles,_,_=measure(root/'.storage')
    return dict(builds=len(records),bytes=sum(r['size'] for r in records.values())+overhead,files=sum(r['files'] for r in records.values())+overfiles,
                eligible=len(eligible),reclaimable=sum(r['size'] for r in eligible),days=days,records=records,active=bool(active))


def summary(root,days):
    with gate(root):return inventory(root,days)


def review(root,days):
    with gate(root) as state:
        result=inventory(root,days);identity=secrets.token_hex(16);token=secrets.token_hex(32)
        plans=state/'reviews';plans.mkdir(exist_ok=True);safe_path(root,plans)
        plan=dict(created=time.time(),days=days,token=token,
                  targets={r['id']:r['stamp'] for r in result['records'].values() if not r['reason']})
        (plans/(identity+'.json')).write_text(json.dumps(plan))
        return identity,token,result


def cleanup(root,identity,token,days,settings=None):
    if not re.fullmatch(r'[a-f0-9]{32}',identity):raise ValueError('Invalid cleanup review.')
    with gate(root) as state:
        if settings is not None:days=retention(settings)
        plan_path=safe_path(root,state/'reviews'/(identity+'.json'));plan=read(plan_path)
        if not secrets.compare_digest(plan['token'],token) or plan['days']!=days or time.time()-plan['created']>600:
            raise ValueError('Cleanup review expired or settings changed. Review again.')
        current=inventory(root,days);candidates={k for k,r in current['records'].items() if not r['reason'] and plan['targets'].get(k)==r['stamp']}
        # A changed/unreviewed survivor can invalidate its entire old family.
        changed=True
        while changed:
            changed=False
            for key,r in current['records'].items():
                if key not in candidates:
                    for dep in r['deps'] & candidates:candidates.remove(dep);changed=True
        trash=state/'trash';trash.mkdir(exist_ok=True);safe_path(root,trash)
        batch=trash/secrets.token_hex(16);batch.mkdir()
        staged=[];failures=[];removed=freed=0
        try:
            for key in sorted(candidates):
                path=safe_path(root,Path(root)/key)
                _,_,_,unsafe=measure(path)
                if unsafe:raise ValueError('Unsafe contents appeared during cleanup.')
                path.rename(batch/key);staged.append(key)
        except (OSError,ValueError):
            for key in reversed(staged):
                try:(batch/key).rename(Path(root)/key)
                except OSError:failures.append(key+' requires recovery from cleanup staging')
            return dict(removed=0,bytes=0,skipped=len(plan['targets']),failures=failures+['Cleanup staging failed; no deletion started.'])
        for key in staged:
            try:
                target=safe_path(root,batch/key)
                shutil.rmtree(target);removed+=1;freed+=current['records'][key]['size']
            except (OSError,ValueError):
                failures.append(key+' remains in private cleanup staging; operator attention required')
                break  # Preserve remaining staged work rather than continue after a failure.
        if failures:
            for key in staged[removed+1:]:
                try:(batch/key).rename(Path(root)/key)
                except OSError:failures.append(key+' remains staged')
        try:batch.rmdir()
        except OSError:pass
        plan_path.unlink()
        return dict(removed=removed,bytes=freed,skipped=len(plan['targets'])-removed,failures=failures)
