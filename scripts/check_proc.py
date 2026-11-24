import psutil

p = psutil.Process(2120)
print(f"PID 2120 status: {p.status()}, name: {p.name()}, exe: {p.exe()}")
print(f"Num threads: {p.num_threads()}")
print(f"Children: {p.children(recursive=True)}")
print(f"Parent: {p.parent()}")

for proc in psutil.process_iter(['pid', 'name', 'status']):
    try:
        n = proc.info['name'].lower()
        if 'hearth' in n or 'battle' in n or 'agent' in n:
            print(f"  {proc.info['pid']}: {proc.info['name']} ({proc.info['status']})")
    except Exception:
        pass
