"""从 docker image inspect 的 RepoDigests 输出中提取指定仓库摘要。"""
import sys


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: extract_image_digest.py <repo@sha256:>", file=sys.stderr)
        return 2
    prefix = sys.argv[1]
    for line in sys.stdin:
        candidate = line.strip()
        if candidate.startswith(prefix):
            print(candidate)
            return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
