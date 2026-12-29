"""Set group permissions on the private, newly extracted roots before calibration."""
from pathlib import Path
import json,os,shutil,stat,sys,subprocess
root=Path.cwd()
def allow(d):
    if not d.is_dir() or d.is_symlink():
        raise ValueError('unsafe writable directory '+str(d))
    # Do not traverse links into other paths, or grant access on the host.
    subprocess.run(['find',str(d),'-xdev','(','-type','d','-o','-type','f',')',
        '-exec','chgrp','50700','{}','+','-exec','chmod','g+rwX','{}','+'],check=True)
def prepare(key, *, keep_image_jdk=False):
    if not key or '/' in key or key.startswith('.'):raise ValueError(key)
    info=json.loads((root/'prep/ready'/f'{key}.json').read_text())
    d=root/'bases'/key
    if d.is_symlink() or (d/'root').is_symlink():raise ValueError(key)
    proj=info['workdir']
    assert info['instance_id']==key and len(Path(proj).parts)==2
    if info['language']=='java':
        m2=d/'root/.m2'
        assert not m2.is_symlink()
        if key!='openrefine__openrefine-7176' and not next((m2/'repository').rglob('*.jar'),None):
            raise RuntimeError('missing preloaded Maven repository '+key)
        settings=m2/'settings.xml'
        assert not settings.is_symlink()
        settings.write_bytes((root/'suite/settings.xml').read_bytes())
        if not keep_image_jdk:
            jdk=d/'opt/java/openjdk'
            assert jdk.resolve().is_relative_to(d) and not jdk.is_symlink()
            rel=(jdk/'release').read_text()
            if 'IMPLEMENTOR="BiSheng"' not in rel:
                major=info['env']['JAVA_VERSION'].split('-')[1].split('.')[0]
                sources={'11':root/'prep/jdk/11','17':root/'bases/microsoft__mssql-jdbc-1838/opt/java/openjdk','21':root/'bases/openrefine__openrefine-6161/opt/java/openjdk'}
                src=sources[major]
                assert 'IMPLEMENTOR="BiSheng"' in (src/'release').read_text()
                stage=jdk.parent/'jdk-prepared'
                subprocess.run(['cp','-a','--reflink=auto',src,stage],check=True)
                jdk.rename(jdk.parent/'previous-jdk')
                stage.rename(jdk)
            info['env']['JAVA_VERSION']=next(s.split('"')[1] for s in (jdk/'release').read_text().splitlines() if s.startswith('JAVA_RUNTIME_VERSION='))
    for path in [d/proj.lstrip('/'),d/'root']:
        allow(path)
    prepared=root/'prep/configured'
    prepared.mkdir(exist_ok=True)
    (prepared/(key+'.json')).write_text(json.dumps(info,indent=2,sort_keys=True)+'\n')
    print('configured',key,flush=True)

if __name__=='__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep-image-jdk", action="store_true")
    parser.add_argument("cases", nargs="+")
    args = parser.parse_args()
    for case in args.cases:
        prepare(case, keep_image_jdk=args.keep_image_jdk)
