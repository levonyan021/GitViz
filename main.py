"""GitViz entry point:  python main.py [path-to-repo]"""
import sys

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

from gitviz.icon import app_icon
from gitviz.mainwindow import MainWindow


def apply_dark_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    p = QPalette()
    role = QPalette.ColorRole
    p.setColor(role.Window, QColor("#2b2d30"))
    p.setColor(role.WindowText, QColor("#dfe1e5"))
    p.setColor(role.Base, QColor("#1e1f22"))
    p.setColor(role.AlternateBase, QColor("#2b2d30"))
    p.setColor(role.Text, QColor("#dfe1e5"))
    p.setColor(role.Button, QColor("#3c3f41"))
    p.setColor(role.ButtonText, QColor("#dfe1e5"))
    p.setColor(role.ToolTipBase, QColor("#3c3f41"))
    p.setColor(role.ToolTipText, QColor("#dfe1e5"))
    p.setColor(role.Highlight, QColor("#2f65ca"))
    p.setColor(role.HighlightedText, QColor("#ffffff"))
    p.setColor(role.PlaceholderText, QColor("#7a7e85"))
    p.setColor(QPalette.ColorGroup.Disabled, role.Text, QColor("#6f737a"))
    p.setColor(QPalette.ColorGroup.Disabled, role.ButtonText, QColor("#6f737a"))
    app.setPalette(p)
    app.setStyleSheet("QToolTip { border: 1px solid #555; } QToolBar { spacing: 4px; padding: 3px; }")


def main() -> int:
    if sys.platform == "win32":
        # own taskbar identity, otherwise Windows groups the window under python.exe and shows its icon
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("GitViz.Desktop.GitClient")
    app = QApplication(sys.argv)
    app.setApplicationName("GitViz")
    app.setWindowIcon(app_icon())
    apply_dark_theme(app)
    path = sys.argv[1] if len(sys.argv) > 1 else None
    win = MainWindow(path)
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
