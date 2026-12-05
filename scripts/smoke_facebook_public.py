"""Smoke-test a public album and a video without restarting the bot."""
import argparse
import asyncio
import getpass
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from dotenv import load_dotenv


async def run(urls):
    from services.platforms.facebook_media import download_facebook_media

    os.environ["FACEBOOK_PUBLIC_SOURCE"] = "igramapi"
    ok = True
    for idx, url in enumerate(urls, 1):
        with TemporaryDirectory(prefix="facebook-smoke-") as directory:
            result = await download_facebook_media(url, output_dir=directory)
            if not result or not result.media_list:
                print(f"Teste {idx}: nenhuma mídia verificável.")
                ok = False
                continue
            photos = sum(x.type == "photo" for x in result.media_list)
            videos = sum(x.type == "video" for x in result.media_list)
            size = sum(Path(x.url).stat().st_size for x in result.media_list)
            print(
                f"Teste {idx}: {photos} foto(s), {videos} vídeo(s), "
                f"{len(result.media_list)}/{result.facebook_expected} anexos, "
                f"{len(result.description)} caracteres de legenda, {size} bytes."
            )
    return 0 if ok else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("urls", nargs="+", help="Links públicos de posts, Reels ou vídeos")
    args = parser.parse_args()
    load_dotenv()
    if not os.environ.get("IGRAMAPI_API_KEY", "").strip():
        os.environ["IGRAMAPI_API_KEY"] = getpass.getpass("Chave IGramAPI (oculta): ").strip()
    if not os.environ["IGRAMAPI_API_KEY"]:
        parser.error("uma chave da IGramAPI é necessária")
    raise SystemExit(asyncio.run(run(args.urls)))


if __name__ == "__main__":
    main()
