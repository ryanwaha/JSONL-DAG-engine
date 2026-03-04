import argparse
import os

from dotenv import load_dotenv
from google import genai


def main() -> None:
    load_dotenv()

    api_key = os.getenv("GEMINI_API") or os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise SystemExit("Missing API key. Set GEMINI_API or GEMINI_API_KEY.")

    parser = argparse.ArgumentParser(description="Minimal Gemini streaming demo")
    parser.add_argument(
        "--model",
        default="gemini-2.5-flash-lite",
        help="Gemini model name (default: gemini-2.5-flash-lite)",
    )
    parser.add_argument(
        "--prompt",
        default="請用三句話介紹台灣夜市文化。",
        help="Input prompt",
    )
    args = parser.parse_args()

    client = genai.Client(api_key=api_key)

    stream = client.models.generate_content_stream(
        model=args.model,
        contents=args.prompt,
    )

    for chunk in stream:
        if chunk.text:
            print(chunk.text, end="", flush=True)

    print()


if __name__ == "__main__":
    main()
