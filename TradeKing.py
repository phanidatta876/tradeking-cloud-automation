"""TradeKing desktop launcher: engine + local server + native window."""
import multiprocessing
import os
import subprocess
import sys
import time


def main():
    from tk.live import Engine
    from tk.server import serve

    engine = Engine()
    port = serve(engine, int(os.environ.get("TRADEKING_PORT", "0")))
    url = f"http://127.0.0.1:{port}/"
    print(f"TradeKing running at {url}", flush=True)
    if "--server" in sys.argv:
        while True:
            time.sleep(3600)
    try:
        import webview
        webview.create_window("EngineAutomation", url, width=1500, height=950,
                              min_size=(1100, 700), background_color="#0a0e17")
        webview.start()
    except Exception as e:
        print("Native window unavailable, opening Edge app window:", e, flush=True)
        edge = None
        for p in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                  r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
            if os.path.exists(p):
                edge = p
        if edge:
            subprocess.Popen([edge, f"--app={url}", "--window-size=1500,950"])
        else:
            import webbrowser
            webbrowser.open(url)
        print("Close this window to stop TradeKing.", flush=True)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
    engine.shutdown()
    os._exit(0)


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
