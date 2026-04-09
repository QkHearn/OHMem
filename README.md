# mem — OpenHarmony 内存采样 CLI

通过 **hdc** 对指定进程执行 **hidumper --mem**，把结果解析后写入 **CSV**，并可生成 **HTML** 趋势报告。适用于桌面（Python）或打包成 **Windows exe** 使用。

## 前置条件

- 已安装 **Python 3.9+**（开发 / 直接运行脚本时）
- 设备已连接，**hdc** 在系统 `PATH` 中且可执行 `hdc shell`
- 目标进程包名默认可用（默认 `com.ohos.sceneboard`，可改）

## 依赖与安装

| 场景 | 说明 |
|------|------|
| 日常运行 `mem.py` | **仅需标准库**，不需要 `pip install` 任何包 |
| 打包 exe | 安装可选依赖：`pip install -r requirements.txt`（内含 PyInstaller） |
| Python 版本 | **3.9+**（推荐 3.10+） |

```bash
# 可选：虚拟环境 + 仅安装打包工具
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

## 直接运行（不打包）

在项目目录下：

```bash
python mem.py --help
python mem.py grab
python mem.py grab before
python mem.py report
```

**注意：** 全局参数 `--pid` 必须写在子命令**前面**：

```bash
python mem.py --pid com.your.app grab mylabel
```

## 编译为 exe（PyInstaller）

1. 安装打包依赖（与上面 `requirements.txt` 一致）：

```bash
pip install -r requirements.txt
```

2. 在 `mem.py` 所在目录执行：

```bash
pyinstaller --onefile --console mem.py
```

3. 生成的可执行文件通常在 `dist/mem.exe`（Windows）或 `dist/mem`（macOS/Linux）。

**使用 exe 时建议：**

- 在**同一工作目录**下运行（会生成 `mem_*.csv`、`report_*.html`）
- 确保 **hdc** 仍在系统 PATH 中
- 控制台程序需加 `--console`；若不要黑窗口可改 `--windowed`（但看不到日志，一般不推荐）

## 子命令说明

| 子命令 | 作用 |
|--------|------|
| `grab [label]` | `hidumper --mem <pid>`，追加写入 `mem_时间戳.csv` |
| `gc` | `hidumper --mem-jsheap <pid> --gc` |
| `reboot` | `hdc shell reboot` |
| `light` | 延长熄屏时间（`power-shell timeout`） |
| `pipeline` | 自动化流程：亮屏 → 重启 → 等待 → GC → 多次交互采样 → 再 GC（见下） |
| `report` | 读取当前目录下所有 `mem_*.csv`，生成 `report_时间戳.html` |

查看某子命令帮助：

```bash
python mem.py grab --help
```

## 环境变量

| 变量 | 含义 |
|------|------|
| `OHOS_MEM_PID` | 默认进程名（与 `--pid` 一致用途；命令行 `--pid` 会覆盖解析时的默认值） |
| `MEM_WAIT_QUIET` | 设为 `1` / `true` / `yes` / `on` 时，`pipeline` 内等待阶段**不打印**进度，等同静默 `sleep` |

## 输出文件

- **`mem_YYYYMMDD_HHMMSS.csv`**：每次 `grab` 按**执行时刻**生成文件名；同一秒内多次 `grab` 会**追加**到同一文件，否则是新文件
- **`report_YYYYMMDD_HHMMSS.html`**：`report` 每次运行新建一份；会合并读取当前目录下所有 **`mem_*.csv`**，需其中至少两条记录能解析出 **Total** 行的 PSS 才做趋势

## pipeline 流程简述

1. `light` → `reboot` → 等待约 5 分钟（带剩余时间提示）  
2. `gc` → 等待约 10 秒（带提示）  
3. `grab before` → 循环 4 次等待你回车后 `grab 1..4`  
4. 等待回桌面 → 等待约 2 分钟 → `grab stop` → `gc` → `grab gc`  

长等待会打印**开始时间、预计结束时间、剩余 mm:ss**；若不想刷屏，设置 `MEM_WAIT_QUIET=1`。

## 退出码

- `0`：成功  
- `1`：常见失败（如无 pid、无 csv、report 数据不足等）

## 单元测试

```bash
python -m unittest tests.test_mem -v
```

---

如有新固件 `hidumper` 表头格式变化，以 `tests/test_mem.py` 中样例与解析逻辑为准。
