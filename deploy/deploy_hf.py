"""Deploy the voice agent to a Hugging Face Space (Docker SDK).

    python deploy/deploy_hf.py                       # -> <your HF username>/kosh-voice-agent
    python deploy/deploy_hf.py --space you/my-space  # pick the Space name
    python deploy/deploy_hf.py --no-secrets          # code only, keep existing secrets

Needs HF_TOKEN (a token with write access) and SARVAM_API_KEY in the environment; on
Windows they may also be user environment variables. The Sarvam key (and ADMIN_KEY, if
set) are stored as Space *secrets* through the Hugging Face API. No key is written to a
file: the upload is staged in a temporary folder outside the project.

Since 2026 Hugging Face needs a PRO subscription for Docker Spaces on the free CPU tier
(create_repo answers 402 without one). render.yaml deploys the same app to Render's free tier.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import env  # noqa: E402

# Hugging Face reads Space settings from YAML front matter in the Space's README.
FRONT_MATTER = """---
title: Kosh Bank AI Card Advisor
emoji: 💳
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 7860
pinned: false
short_description: Live multilingual voice agent that sells credit cards
---

"""
# The Space repo doubles as the public code repo, so tests and this script go too
# (.dockerignore keeps them out of the image). Local tool folders such as .claude/ never go.
FILES = ["Dockerfile", ".dockerignore", ".gitignore", "requirements.txt", "requirements-dev.txt"]
DIRS = ["app", "data", "static", "tests", "deploy", "docs"]  # docs: the architecture note as a PDF


def stage(dest: Path) -> None:
    for name in FILES:
        shutil.copy2(ROOT / name, dest / name)
    for name in DIRS:
        shutil.copytree(ROOT / name, dest / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    (dest / "README.md").write_text(FRONT_MATTER + readme, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--space", help="owner/name of the Space (default: <your username>/kosh-voice-agent)")
    parser.add_argument("--private", action="store_true", help="create the Space as private")
    parser.add_argument("--no-secrets", action="store_true", help="upload the code only; leave Space secrets as they are")
    args = parser.parse_args()

    try:
        from huggingface_hub import HfApi
    except ImportError:
        print("Install the deploy dependency first: pip install huggingface_hub", file=sys.stderr)
        return 1

    token = env("HF_TOKEN")
    if not token:
        print("HF_TOKEN is not set (it needs a Hugging Face token with write access).", file=sys.stderr)
        return 1
    sarvam_key = env("SARVAM_API_KEY")
    if not args.no_secrets and not sarvam_key:
        print("SARVAM_API_KEY is not set.", file=sys.stderr)
        return 1

    api = HfApi(token=token)
    space = args.space or f"{api.whoami()['name']}/kosh-voice-agent"
    api.create_repo(space, repo_type="space", space_sdk="docker", private=args.private, exist_ok=True)

    if not args.no_secrets:
        api.add_space_secret(space, "SARVAM_API_KEY", sarvam_key, description="Sarvam AI API subscription key")
        admin_key = env("ADMIN_KEY")
        if admin_key:
            api.add_space_secret(space, "ADMIN_KEY", admin_key, description="Unlocks /api/leads (masked demo leads)")

    with tempfile.TemporaryDirectory() as tmp:
        stage(Path(tmp))
        api.upload_folder(
            folder_path=tmp,
            repo_id=space,
            repo_type="space",
            commit_message="Deploy Kosh Bank voice agent",
            delete_patterns=[f"{d}/**" for d in DIRS],  # drop files removed locally
        )

    owner, name = space.split("/", 1)
    subdomain = f"{owner}-{name}".lower().replace("_", "-").replace(".", "-")
    print(f"Space page: https://huggingface.co/spaces/{space}")
    print(f"App URL:    https://{subdomain}.hf.space   (live once the Docker build finishes, usually 2-4 minutes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
