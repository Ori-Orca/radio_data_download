# 射电巡天数据下载交付

## 按望远镜或项目运行

每个入口默认读取自己的分项目清单。Python 3.9 或更新版本即可运行。所有命令从解压后的根目录执行。

| 数据来源 | 下载入口 | 候选记录 |
|---|---|---:|
| LOFAR | `lofar_process/download.py` | 20,130 |
| MWA | `mwa_process/download.py` | 4 |
| ASKAP | `askap_process/download.py` | 799 |
| VLA | `vla_process/download.py` | 479,954 |
| FAST | `fast_process/download.py` | 15 |
| MeerKAT | `meerkat_process/download.py` | 1,727 |
| SKA SDC1 模拟项目 | `ska_process/download.py` | 26 |
| RGZ 标注项目和 FIRST 切图 | `rgz_process/download.py` | 98,734 |

```bash
# 只预检 FAST 清单
python3 fast_process/download.py --dry-run

# 只下载 LOFAR 的 LoTSS DR2 前两条
python3 lofar_process/download.py --project lotss-dr2 --limit 2 --output /data/Radio/sample

# 只下载 RGZ 标签包和第一张 FIRST 切图
python3 rgz_process/download.py --output /data/Radio/sample --workers 1 --limit 2
```

`--project` 选择某个子清单，项目名见各入口的 `--help`。所有入口共用 `download_radio.py`，按清单第一列保存路径，向第二列 HTTPS 地址发起匿名请求。基本格式检查通过后，临时文件才会移到目标位置。脚本记录成功文件的字节数和 SHA-256，重跑时检查已有文件并继续处理剩余条目。各入口分别写入 `download-<来源>.jsonl`。FITS 的科学内容、坐标和像素仍需单独验收。RGZ 切图由服务器逐张生成，其入口默认每次处理一个请求。其他入口默认同时下载两个文件。

## 指定任意清单

通用入口支持显式指定任意一个 TXT，例如 `python3 download_radio.py links-by-project/fast/fashi-dr2.txt --dry-run`。

总清单 radio_survey_download_inventory.txt 共 601,389 条候选记录。每行依次给出保存相对路径和 HTTPS 地址，以制表符分隔。links-by-project 中按项目划分为 34 份同内容子清单。执行总清单或执行分清单即可。仅匿名下载，受限或失败条目记录原因。

新增 MeerKAT MGCLS DR1 1,727 条、SKA SDC1 26 条、RGZ DR1 98,734 条。RGZ 包括 1 个标签归档和 98,733 个动态生成的 FIRST 切图请求，数量为下载前候选数。examples/rgz 内附已验证的目录包和一个切图样例。
