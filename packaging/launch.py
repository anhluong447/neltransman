"""PyInstaller entry point for the NelManTrans desktop app."""

from nelmantrans.composition.main import main

if __name__ == "__main__":
    raise SystemExit(main())
