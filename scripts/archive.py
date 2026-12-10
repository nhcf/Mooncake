#!/usr/bin/env python3
"""Archive installed Mooncake files and compare Python sources with Git refs.

Runs a read-only, network-disabled container pinned by image ID; hashes package
files, exports an installed-package tarball, then compares .py bytes with fixed
Git commits. No imports of Mooncake, device initialization, or image changes.
Git keeps Python, metadata and manifests; --artifacts keeps full binary bundles.
Success means extraction and comparison completed, not runtime compatibility.
Requires Docker, Git and Python 3.10+ on the host. Existing snapshots are refused.
"""
import argparse
import base64
import csv
import difflib
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tarfile


PROBE = r'''
import hashlib, importlib.metadata as m, json, pathlib, platform, subprocess, sys, sysconfig, urllib.parse
def sha(path):
 h = hashlib.sha256()
 with path.open('rb') as f:
  for block in iter(lambda:f.read(1024*1024),b''): h.update(block)
 return h.hexdigest()
d = m.distribution('mooncake-transfer-engine')
site = pathlib.Path(d.locate_file('')).resolve()
metadata = [p for p in site.glob('*.dist-info') if p.name.startswith('mooncake_transfer_engine-')]
assert len(metadata) == 1, metadata
roots = ['mooncake', 'mooncake_transfer_engine.libs', metadata[0].name]
roots = [n for n in roots if (site/n).exists()]
files = []
elf = {}
for root in roots:
 for p in sorted((site/root).rglob('*')):
  if '__pycache__' in p.parts or p.suffix == '.pyc' or p.is_dir(): continue
  item = {'path':str(p.relative_to(site)), 'size':p.stat().st_size,
          'sha256':sha(p)}
  if p.is_symlink(): item['symlink'] = str(p.readlink())
  files.append(item)
  if p.suffix == '.so' and p.parent == site/'mooncake':
   z = subprocess.run(['readelf','-d',str(p)],check=True,capture_output=True,text=True)
   elf[item['path']] = [s.strip() for s in z.stdout.splitlines()
                       if any(t in s for t in ('NEEDED','RPATH','RUNPATH'))]
vendor = {}
for p in (site/'torch_xmlir').glob('xre/so/libxpucuda.so.1'):
 vendor[str(p)] = sha(p)
outside = [str(f) for f in (d.files or []) if not any(str(f).startswith(r+'/') for r in roots)]
direct = json.loads(d.read_text('direct_url.json') or '{}')
origin = {'direct_url': direct}
url = urllib.parse.urlparse(direct.get('url',''))
if url.scheme == 'file':
 p = pathlib.Path(urllib.parse.unquote(url.path))
 origin.update({'recorded_path':str(p),'present_at_recorded_path':p.is_file()})
print(json.dumps({'version':d.version,'python':sys.version,'executable':sys.executable,
 'soabi':sysconfig.get_config_var('SOABI'),'arch':platform.machine(),'libc':platform.libc_ver(),
 'site_packages':str(site),'roots':roots,'files':files,'elf':elf,'vendor_libraries':vendor,
 'record_entries_outside_snapshot':outside,'original_wheel':origin},indent=2))
'''


def run(args, **kwargs):
    try:
        return subprocess.run(args, check=True, **kwargs)
    except subprocess.CalledProcessError as exc:
        if exc.stderr:
            print(exc.stderr.decode() if isinstance(exc.stderr, bytes) else exc.stderr, file=sys.stderr)
        raise


def digest(stream):
    h = hashlib.sha256()
    for block in iter(lambda: stream.read(1024*1024), b''):
        h.update(block)
    return h.hexdigest()


def git(repo, *args):
    return run(['git', '-C', str(repo), *args], capture_output=True).stdout


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--image', required=True)
    ap.add_argument('--python', required=True)
    ap.add_argument('--key', required=True, help='Binary artifact basename')
    ap.add_argument('--output', type=Path, required=True, help='New snapshot directory')
    ap.add_argument('--repository', type=Path, required=True)
    ap.add_argument('--ref', action='append', required=True)
    ap.add_argument('--artifacts', type=Path, required=True)
    a = ap.parse_args()
    if Path(a.key).name != a.key or a.key in ('.', '..'):
        ap.error('--key must be a single directory name')
    out = a.output.resolve()
    if out.exists():
        ap.error(f'Snapshot already exists: {out}')
    image = json.loads(run(['docker','image','inspect',a.image],capture_output=True,text=True).stdout)[0]
    base = ['docker','run','--rm','--read-only','--network','none','--cpus','1','--memory','1g']
    raw = run(base+['-i','--entrypoint',a.python,image['Id'],'-'],
              input=PROBE,capture_output=True,text=True,timeout=180).stdout
    info = json.loads(raw)
    info['image'] = {'reference':a.image, 'id':image['Id'],
                     'repo_digests':image.get('RepoDigests',[])}
    a.artifacts.mkdir(parents=True,exist_ok=True)
    bundle = a.artifacts/(a.key+'.tar.gz')
    if bundle.exists():
        ap.error(f'Artifact already exists: {bundle}')
    with bundle.open('xb') as f:
        run(base+['--entrypoint','tar',image['Id'],
                  '-C',info['site_packages'],'--exclude=__pycache__','--exclude=*.pyc',
                  '--use-compress-program=gzip -1','-cf','-',*info['roots']],stdout=f,timeout=600)
    with bundle.open('rb') as f:
        bundle_sha = digest(f)
    info['artifact'] = {'name':bundle.name,'size':bundle.stat().st_size,
                        'sha256':bundle_sha,
                        'kind':'installed-package snapshot; not an original wheel'}
    out.mkdir(parents=True)
    expected = {f['path']:f for f in info['files']}
    checked = set()
    python_files = {}
    with tarfile.open(bundle) as tar:
        for member in tar:
            name = member.name
            p = Path(name)
            if p.is_absolute() or '..' in p.parts:
                raise ValueError(f'Unsafe archive path: {name}')
            if member.isdir(): continue
            if name not in expected: raise ValueError(f'Unexpected file: {name}')
            stream = tar.extractfile(member)
            if stream is None: raise ValueError(f'Cannot verify: {name}')
            keep_python = name.startswith('mooncake/') and p.suffix in ('.py','.pyi')
            keep_metadata = any(part.endswith('.dist-info') for part in p.parts)
            # Read selected members once: backward gzip seeks re-decompress large ELF payloads.
            data = stream.read() if keep_python or keep_metadata else None
            file_sha = hashlib.sha256(data).hexdigest() if data is not None else digest(stream)
            assert file_sha == expected[name]['sha256'], name
            checked.add(name)
            if keep_python:
                dest = out/'python'/p
                python_files[str(p.relative_to('mooncake'))] = data
            elif keep_metadata:
                dest = out/'metadata'/Path(*p.parts[1:])
            else: continue
            dest.parent.mkdir(parents=True,exist_ok=True)
            dest.write_bytes(data)
    assert checked == set(expected), sorted(set(expected)-checked)
    info['verified_archive_files'] = len(checked)
    record = out/'metadata'/'RECORD'
    records = {r[0]:r[1] for r in csv.reader(record.read_text().splitlines())}
    audit = {'matching_sha256':0, 'mismatch':[], 'unrecorded':[], 'no_sha256':[]}
    for name, item in expected.items():
        value = records.get(name)
        if value is None:
            audit['unrecorded'].append(name)
        elif not value.startswith('sha256='):
            audit['no_sha256'].append(name)
        else:
            actual = base64.urlsafe_b64encode(bytes.fromhex(item['sha256'])).decode().rstrip('=')
            if value[7:] == actual: audit['matching_sha256'] += 1
            else: audit['mismatch'].append(name)
    info['installed_record_audit'] = audit
    (out/'manifest.json').write_text(json.dumps(info,indent=2)+'\n')
    comparisons = []
    for ref in a.ref:
        commit = git(a.repository,'rev-parse',ref+'^{commit}').decode().strip()
        prefix = 'mooncake-wheel/mooncake/'
        names = git(a.repository,'ls-tree','-r','--name-only',commit,'--',prefix).decode().splitlines()
        sources = {n[len(prefix):]:git(a.repository,'show',commit+':'+n)
                   for n in names if n.endswith(('.py','.pyi'))}
        result = {'ref':ref,'commit':commit,'identical':[],'modified':[],
                  'image_only':[],'source_only':[]}
        patch = []
        for n in sorted(set(sources)|set(python_files)):
            old, new = sources.get(n), python_files.get(n)
            kind = ('image_only' if old is None else 'source_only' if new is None
                    else 'identical' if old == new else 'modified')
            result[kind].append(n)
            if kind != 'identical':
                lines = difflib.unified_diff((old or b'').decode().splitlines(True),
                    (new or b'').decode().splitlines(True),fromfile=f'{commit}/{prefix}{n}',
                    tofile=f'python/mooncake/{n}')
                patch.extend(line if line.endswith('\n') else line+'\n\\ No newline at end of file\n'
                             for line in lines)
        name = ref.replace('/','_')+'.patch'
        (out/'comparisons').mkdir(exist_ok=True)
        (out/'comparisons'/name).write_text(''.join(patch))
        result['patch'] = 'comparisons/'+name
        comparisons.append(result)
    (out/'comparison.json').write_text(json.dumps(comparisons,indent=2)+'\n')
    print(json.dumps({'key':a.key,'version':info['version'],'files':len(checked),
          'artifact_bytes':info['artifact']['size'],'comparisons':[
          {**{k:r[k] for k in ('ref','commit')},
           **{k:len(r[k]) for k in ('identical','modified','image_only','source_only')}}
          for r in comparisons]},indent=2))


if __name__ == '__main__':
    main()
