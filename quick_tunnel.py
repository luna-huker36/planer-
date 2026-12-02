import json
import os
import re
import shutil
from contextlib import contextmanager
from queue import Empty, Queue
from subprocess import PIPE, STDOUT, Popen, TimeoutExpired
from threading import Thread

TUNNEL_URL = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com\b")


def cloudflare_address(output):
    address = None
    connected = False
    for line in output:
        if "edge discovery: error looking up Cloudflare edge IPs" in line:
            return None
        if address is None and (match := TUNNEL_URL.search(line)):
            address = match[0]
        if "Registered tunnel connection" in line:
            connected = True
        if address and connected:
            return address
    return None


def ngrok_address(output):
    for line in output:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("msg") == "started tunnel":
            address = entry.get("url")
            if isinstance(address, str) and address.startswith("https://"):
                return address
    return None


def read_address(output, addresses, discover):
    try:
        addresses.put(discover(output))
        for _ in output:
            pass
    except OSError:
        pass


@contextmanager
def tunnel_process(command, discover, timeout):
    environment = {key: value for key, value in os.environ.items() if not key.startswith("TELEGRAM_")}
    task = Popen(command, env=environment, stdout=PIPE, stderr=STDOUT, text=True,
                 encoding="utf-8", errors="replace")
    addresses = Queue()
    reader = Thread(target=read_address, args=(task.stdout, addresses, discover), daemon=True)
    reader.start()
    try:
        try:
            address = addresses.get(timeout=timeout)
        except Empty:
            address = None
        yield address if task.poll() is None else None
    finally:
        if task.poll() is None:
            task.terminate()
            try:
                task.wait(timeout=5)
            except TimeoutExpired:
                task.kill()
                task.wait()
        reader.join(timeout=1)
        task.stdout.close()


@contextmanager
def quick_tunnel(port):
    origin = f"http://127.0.0.1:{port}"
    if cloudflared := shutil.which("cloudflared"):
        command = [cloudflared, "tunnel", "--no-autoupdate", "--loglevel", "info", "--url", origin]
        with tunnel_process(command, cloudflare_address, 30) as address:
            if address:
                yield address
                return

    if ngrok := shutil.which("ngrok"):
        print("Подключаем временный HTTPS-адрес через ngrok…", flush=True)
        command = [ngrok, "http", origin, "--inspect=false", "--log=stdout",
                   "--log-format=json", "--log-level=info"]
        with tunnel_process(command, ngrok_address, 20) as address:
            if address:
                print("Если Telegram покажет страницу ngrok, нажми Visit Site.", flush=True)
                yield address
                return

    raise ValueError("Временный HTTPS-адрес недоступен. Проверь cloudflared или настроенный ngrok либо укажи TELEGRAM_WEBAPP_URL.")
