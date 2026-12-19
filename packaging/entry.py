"""PyInstaller 打包入口（等价于控制台脚本 chartproof = chartproof.launch:main）。"""

from chartproof.launch import main

if __name__ == "__main__":
    raise SystemExit(main())
