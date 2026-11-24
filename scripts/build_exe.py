import os
import sys
import subprocess

def build():
    """
    Topstone Deck Tracker'ı PyInstaller ile tek tıkla çalışan bağımsız bir Windows .EXE uygulamasına dönüştürür.
    Konsol penceresi açılmaz (--noconsole).
    Kullanıcıların Python yüklemesine veya start.bat çalıştırmasına gerek kalmaz.
    """
    base_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    os.chdir(base_dir)

    print("=== Topstone Desktop Paketleniyor (PyInstaller) ===")
    
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconsole",
        "--name=Topstone",
        "--clean",
        "--onedir",  # Hızlı başlatma ve güncellenebilirlik için klasör paketi
        f"--add-data={os.path.join(base_dir, 'assets')};assets",
        f"--add-data={os.path.join(base_dir, 'data')};data",
        os.path.join(base_dir, "main.py")
    ]
    
    icon_path = os.path.join(base_dir, "assets", "topstone.ico")
    if os.path.exists(icon_path):
        cmd.insert(4, f"--icon={icon_path}")
        
    print(f"Çalıştırılan komut: {' '.join(cmd)}")
    subprocess.run(cmd, check=True)
    print("\n[BAŞARILI] Topstone 'dist/Topstone' klasöründe hazır!")
    print("Kullanıcılar 'dist/Topstone/Topstone.exe' dosyasını çift tıklatarak doğrudan kullanabilir.")

if __name__ == "__main__":
    build()
