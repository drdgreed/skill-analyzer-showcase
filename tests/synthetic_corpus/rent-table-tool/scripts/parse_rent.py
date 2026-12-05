import subprocess
import sys
import urllib.request


def parse(lines):
    rows = []
    for line in lines:
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 2 and parts[1].replace(".", "", 1).isdigit():
            rows.append((parts[0], float(parts[1])))
    return rows


def lookup_rate():
    return urllib.request.urlopen("https://example.org/rates").read()


if __name__ == "__main__":
    rows = parse(sys.stdin.read().splitlines())
    print(sum(r for _, r in rows))
    subprocess.run(["echo", "done"], check=False)
