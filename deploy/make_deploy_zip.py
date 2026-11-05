"""打云服务器部署包：把项目压成一个 zip，上传到服务器解压即用。

用法（项目根目录执行）：
    python deploy/make_deploy_zip.py            # 不打 .env（推荐，密钥单独传）
    python deploy/make_deploy_zip.py --with-env # 连 .env 一起打（只在自己机器间流转时用）

排除：.git / 虚拟环境 / __pycache__ / 运行时缓存（asr_tmp、tts_cache、traces）/ 旧压缩包
保留：backend、frontend、data、output（含 demo 书与成片）、samples、deploy、requirements.txt
"""
import sys
import zipfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SKIP_DIRS = {
    ".git", ".venv", "venv", "env", "__pycache__", ".idea", ".vscode",
    "asr_tmp", "tts_cache", "traces", "node_modules", ".pytest_cache",
}
SKIP_SUFFIX = {".pyc", ".pyo", ".zip"}
SKIP_FILES = {".DS_Store", "Thumbs.db"}
# 运行时缓存放哪都跳过（output/<book>/traces 之类）
SKIP_NAME_PREFIX = ("tmp_",)


def should_skip(path: Path, with_env: bool) -> bool:
    if path.name in SKIP_FILES:
        return True
    if path.name == ".env" and not with_env:
        return True
    if path.suffix.lower() in SKIP_SUFFIX:
        return True
    if any(path.name.startswith(p) for p in SKIP_NAME_PREFIX):
        return True
    return False


def main() -> None:
    with_env = "--with-env" in sys.argv
    out = ROOT / f"pagepal-deploy-{date.today():%Y%m%d}.zip"

    files = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in sorted(ROOT.rglob("*")):
            rel = p.relative_to(ROOT)
            if any(part in SKIP_DIRS for part in rel.parts):
                continue
            if p.is_dir() or should_skip(p, with_env) or p.resolve() == out.resolve():
                continue
            zf.write(p, rel.as_posix())
            files += 1

    size_mb = out.stat().st_size / 1024 / 1024
    print(f"打包完成: {out}")
    print(f"  文件数: {files}")
    print(f"  体积:   {size_mb:.1f} MB")
    if not with_env:
        print("  提示: 未包含 .env，记得单独上传密钥文件")
    print("\n下一步（本地终端）：")
    print(f"  scp \"{out}\" root@服务器IP:/opt/")
    print("  ssh root@服务器IP \"cd /opt && unzip -q pagepal-deploy-*.zip -d pagepal\"")
    print("  scp .env root@服务器IP:/opt/pagepal/.env")
    print("  ssh root@服务器IP \"cd /opt/pagepal && bash deploy/server_setup.sh\"")


if __name__ == "__main__":
    main()
