"""Build the R8 file-only Windows retest kit on the reference host."""
import argparse
import hashlib
from pathlib import Path
import shutil
import tempfile
import zipfile

from rust_baseline import ART, GROUPS, ROOT, REFERENCE, inputs, check, digest, load, save
from rust_carve_fixtures import mixed, fragments
from rust_fat_fixtures import batch, exfat, payload

SAMPLES = {
    2001: "f141aa5f2fcfbac6e5820af70891097aa4053f75f081b4396d53a98b478a246f",
    35001: "8c4607eb0af62661227b9e2a9128a45cf2f7591284006d1564b2f3b8f0ddda12",
    1000: "42b0318700bdce17ddff337eefe486b538aaa7c1f398bae67ad3b80ce422318d",
}


def copy_known(src, dst, sha=None):
    src=src.resolve(strict=True)
    check(src.is_relative_to(ART) and src.is_file(),src)
    dst.parent.mkdir(parents=True,exist_ok=True)
    check(not dst.exists(),dst)
    shutil.copyfile(src,dst)
    check(digest(dst)==(sha or digest(src)),src)


def fixture(src,dest):
    for name in ("environment.json","result.json","stages.json","originals.manifest.json",
                 "recycle-evidence.json","write-pressure.json"):
        if (src/name).is_file():
            copy_known(src/name,dest/name)
    for row in load(src/"stages.json"):
        for k in ("image","manifest"):
            name=row[k]
            check(Path(name).name==name and name.endswith((".img",".manifest.json")),name)
            copy_known(src/name,dest/name,row["sha256"] if k=="image" else None)
    for item in load(src/"originals.manifest.json")["files"]:
        path=Path(item["relative_path"])
        check(not path.anchor and ".." not in path.parts,path)
        copy_known(src/"originals"/path,dest/"originals"/path,item["sha256"])


def build(out,inventory):
    out.mkdir()
    known=inputs()
    for key in ("ntfs","exfat"):
        check(tuple(map(digest,known[key]))==REFERENCE[key],key)
    groups=[]
    for n,(path,sha) in enumerate(GROUPS.items()):
        prior=ART/path
        facts=prior/"validated-inputs.json"
        check(digest(facts)==sha,prior)
        obj=load(facts)
        parts=Path(obj["root"]).parts
        src=ROOT.joinpath(*parts[parts.index("artifacts"):]).resolve(strict=True)
        check(src.is_relative_to(ART) and src.name.endswith(obj["fixture_id"]),src)
        if not n:
            check(known["ntfs"][0].parent==src,src)
        name=f"ntfs{n}"
        fixture(src,out/name)
        rows=[]
        for row in obj["stages"]:
            v=load(prior/row["stage"]/"verification.json")
            rows.append([v[k] for k in ("total_targets","exact_content_matches","correct_paths")])
        groups.append(dict(name=name,expected=rows))
    check([sum(row[i] for g in groups for row in g["expected"]) for i in range(3)]==[272,176,172],groups)
    fixture(known["exfat"][0].parent,out/"exfat")
    layouts=[]
    for row in load(inventory)["layouts"]:
        name=row["id"]
        check(Path(name).name==name,name)
        p=(ROOT/row["image"]).resolve(strict=True)
        copy_known(p,out/(name+".img"),row["image_sha256"])
        m=p.parent/"manifest.json"
        check(digest(m)==row["manifest_sha256"],m)
        manifest=load(m)
        targets=[]
        if manifest.get("directory_records")!=0:
            for target in manifest["files"]:
                orig=(p.parent/"originals"/target["relative_path"]).resolve(strict=True)
                check(orig.is_relative_to(ART) and digest(orig)==target["sha256"],orig)
                if target["expectation"]!="excluded":
                    targets.append(target)
        save(out/(name+".json"),dict(schema_version=1,files=targets))
        layouts.append(dict(name=name,sector=row["sector"],offset=row["offset"],
                            expected=sum(t["expectation"]=="match" for t in targets),count=len(targets)))
    check(len(layouts)==14,"D2")
    for n,expected in SAMPLES.items():
        path=out/f"load{n}.img"
        if n==1000:
            batch(path)
        else:
            exfat(path,n,33000 if n==35001 else 0)
        check(digest(path)==expected,n)
    def sha(b):
        return hashlib.sha256(b).hexdigest()
    jpeg,manifest=known["jpeg"]
    copy_known(jpeg,out/"fragmented.img",REFERENCE["jpeg"][0])
    copy_known(manifest,out/"jpeg.json")
    check(digest(jpeg.with_name("original.jpg"))==load(manifest)["files"][0]["sha256"]==REFERENCE["jpeg"][1],
          "frozen JPEG")
    (out/"mixed").mkdir()
    formats=[]
    def register(name,img,offset,sector,targets,reassemble=False):
        dst=out/"mixed"/(name+".img")
        check(not dst.exists(),dst)
        shutil.copyfile(img,dst)
        check(digest(dst)==digest(img),img)
        formats.append(dict(image=dst.name,offset=offset,sector=sector,reassemble=reassemble,
                            targets=[dict(kind=k,sha256=sha(b)) for _,k,b in targets]))
    with tempfile.TemporaryDirectory(dir=ROOT/".tmp",prefix="r8-kit-") as tmp:
        for item in mixed(Path(tmp)):
            register(*item)
        for ambiguous in (False,True):
            img,targets=fragments(Path(tmp),ambiguous)
            register("conflict" if ambiguous else "pairs",img,0,512,targets,True)
    save(out/"tests.json",dict(groups=groups,layouts=layouts,formats=formats,
         files=[sha(payload(i)) for i in range(1000)],inventory=digest(inventory)))


def package(out,exe):
    check(out.is_dir() and (out/"tests.json").exists(),out)
    for f in [exe,ROOT/"tools/check_rust_standalone.ps1"]:
        destination=out/("recovery.exe" if f==exe else f.name)
        check(not destination.exists(),destination)
        shutil.copyfile(f,destination)
    with (out/"README.txt").open("x",encoding="utf-8-sig") as stream:
        stream.write("""拾回 R8 干净 Windows 复验包，仅供本地验收。不要公开分发测试材料。

使用没有安装 Python、Qt、TSK 的独立 Windows x64 实例。请另行记录系统版本、
镜像来源及已安装软件清单。自动检查 PATH 和运行时模块不能证明系统未安装软件。
无需管理员权限。请先核对压缩包的 SHA-256，完整解压到短路径，例如 D:\\R8。
请在解压目录打开 64 位 PowerShell，使用不存在的输出目录运行。

.\\check_rust_standalone.ps1 -Output D:\\R8-result

脚本先后复核所有输入和程序摘要，运行文件镜像 D1 至 D5 的可携带用例。
result.json 记录结果与已加载模块，commands.jsonl 保留逐条命令的退出码和输出。
复验失败时请保留整个输出目录。重试换新目录，勿覆盖第一次结果。
将输出目录送回独立对照端后用旧验证器复核，无需在干净机安装旧版。
参数 -LocalIsolation 仅供开发机自检。无论用哪种参数，脚本都不会自行判定干净机。

包括 NTFS 18 个阶段、FAT 14 个布局、exFAT、目录压力、千文件导出、组合深扫、
碎片重组和文件一致性检查。NTFS 历史样本存在已知不可恢复目标，测试逐项核对
原有结果。命令返回 1 的这些场景有意保留，绝不按原件全部恢复统计。
不含真实设备、挂载、故障注入版、128 GiB 性能输入、旧引擎或桌面端。
""")
    inventory={p.relative_to(out).as_posix():digest(p) for p in sorted(out.rglob("*")) if p.is_file()}
    check([n for n in inventory if n.lower().endswith((".exe",".dll",".py",".pyd",".cmd",".bat"))]==["recovery.exe"],
          "unexpected runtime")
    save(out/"sha256.json",[dict(name=k,sha256=v) for k,v in inventory.items()])
    bundle=out.with_suffix(".zip")
    with zipfile.ZipFile(bundle,"x",zipfile.ZIP_DEFLATED,compresslevel=3) as z:
        for name in [*inventory,"sha256.json"]:
            z.write(out/name,name)
    with zipfile.ZipFile(bundle) as z:
        check(z.testzip() is None,"ZIP CRC")
    save(bundle.with_suffix(".summary.json"),dict(exe=digest(exe),sha256=digest(bundle),bytes=bundle.stat().st_size,
         expanded=sum(p.stat().st_size for p in out.rglob("*") if p.is_file()),entries=len(inventory)+1))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--inventory",type=Path,default=ART/"r0-inventory-20261216-final/inventory.json")
    parser.add_argument("--exe",type=Path)
    args=parser.parse_args()
    if args.exe:
        package(args.output.resolve(strict=True),args.exe.resolve(strict=True))
    else:
        build(args.output.absolute(),args.inventory)
