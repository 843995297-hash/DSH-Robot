# This is a sample Python script.
import sys
import os
from operator import truediv

# Press Shift+F10 to execute it or replace it with your code.
# Press Double Shift to search everywhere for classes, files, tool windows, actions, and settings.

# coding=utf-8
print("loading")
import Algrm_Luowen
import socket
import csv
import matplotlib.pyplot as plt
import numpy as np
from scipy import signal
import Algrm_Luowen
import struct
import myPlot
import time
import threading
import requests
from requests.auth import HTTPBasicAuth
import openpyxl
from datetime import datetime

print("loading2")

sockets = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

# ---- 帧协议常量 / 错误日志路径（B1/B2 依赖）----
FRAME_HEAD = b"##"
FRAME_TAIL = b"!!"
# ---- 峰值检测稳健化（P11）开关的环境变量名 ----
# 全部不设 = 关闭 = 与改造前的 data_findPeakTrough 完全等价（可回退）。
PEAKS_ENV_ENABLE = "LW_PEAKS_ENABLE"        # 1/true/yes/on → 启用稳健检测
PEAKS_ENV_PROM_MM = "LW_PEAKS_PROM_MM"      # prominence 下限，**单位 mm**（y 工程量）
PEAKS_ENV_PROM_FRAC = "LW_PEAKS_PROM_FRAC"  # 备选：按 (ymax-ymin) 的比例给下限
PEAKS_ENV_PITCH_MM = "LW_PEAKS_PITCH_MM"    # 物理螺距 mm，>0 时用它换算 distance（点数）
# ---- 夹角多点统计（P0-1）开关 ----
# 不设/0 = 关闭 = self.result_flank 恒为 None、不新增日志、PLC 报文与判定一字不动。
JIAJIAO_ENV_MULTI = "LW_JIAJIAO_MULTI"      # 1/true/yes/on → 记录 4 组牙侧内角统计
# ---- Huber 稳健拟合（P2-1）开关：大径/中径基准线 ----
# 不设/0 = 关闭 = 原样调用 np.polyfit(x, y, 1)，与改造前逐字节等价（可回退）。
HUBER_ENV_ENABLE = "LW_HUBER_ENABLE"        # 1/true/yes/on → 基准线走 Huber IRLS 稳健拟合
# ---- prominence 安全上限（t8 / 复核 finding F1）----
# 实测有效区间 0.05~0.10mm；超过 0.5mm（5 倍余量）只会进入崩溃区，
# 故 peaksConfig() 直接拒用并退回 legacy，不再让现场靠"别调太大"口头约定。
PEAKS_PROM_MAX = 0.5
# ---- 稳健分支的最小峰/谷数默认值（t8）----
# 下游 Algrm_Luowen.LuoJiajiao 硬取 num_peak_3[0..2] / num_trough_3[0..2]，
# cutData 还要 num_trough_3[midTrough + cutLen]，所以峰谷太少必然越界。
PEAKS_MIN_COUNT = 6
# ---- pitch 安全上限（t12 / 复核 finding F3b）----
# 实测（5 份现场 CSV）：1.5mm 5/5 全安全；1.7/1.8 形态已漂（18/18）；
# 1.9mm 起崩（Algrm_Luowen.LuoJiajiao IndexError）；2.0mm（M2 标准螺距）3/5 崩；
# 2.5mm 5/5 全崩；3.0~5.0mm 2~3/5 崩。崩溃断崖就在 1.8→1.9，故上限取 1.5mm。
# 超限时 peaksConfig() 判为不启用，整条退回 legacy（等同关态），并打一行告警。
PEAKS_PITCH_MAX = 1.5
MIN_FRAME_LEN = 2 + 4 + 1 + 2      # 帧头2 + 长度4 + 校验1 + 帧尾2；再短的帧连长度都读不到
ERROR_LOG_PATH = "D:\\lW_JianCe\\DzicsPic\\test.txt"


def writeErrorLog(e, tag="SUB ERROR"):
    """把异常写进现场回溯日志，带时间戳与轮次标记。

    写日志本身失败（目录不存在/被占用）绝不能再抛出去，
    否则会反过来打断正在降级回传的调用方（B1）。
    """
    line = "%s %s IS : %s: %s\n" % (
        datetime.now().strftime("%Y-%m-%d %H:%M:%S"), tag, e.__class__.__name__, e)
    print(line, end="")
    try:
        with open(ERROR_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception as ex:
        print("writeErrorLog FAILED:", ex.__class__.__name__, ex)


def buildCrossCols(lw):
    """把 lw.cross 摊成 8 个日志列（S2）。

    lw.cross 只在 LeiXin=1 的 getLuoJiajiao() 里赋值；LeiXin=2 走 DZ_2255()，
    没有拟合峰谷线，cross 恒为 None。日志列只是留档，缺值必须留空，
    不允许因为取 None[0][0] 把整轮测量结果炸成 NG。
    """
    if lw.cross is None:
        return [None] * 8
    try:
        return [round(lw.cross[0][0], 3), round(lw.cross[1][0], 3),
                round(lw.cross[0][1], 3), round(lw.cross[1][1], 3),
                round(lw.cross[2][0], 3), round(lw.cross[3][0], 3),
                round(lw.cross[2][1], 3), round(lw.cross[3][1], 3)]
    except (IndexError, TypeError, ValueError) as e:
        print("cross 列取值失败，按留空处理:", e)
        return [None] * 8


# def main():
#     while True:
#         t = threading.Thread(target=TongXun)
#         t.start()
#         t.join()


def main():
    sockets = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sockets.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sockets.bind(("192.168.10.232", 19967))  # 绑定服务器的ip和端口
    sockets.settimeout(5)
    while True:
        try:
            print("等待接收")
            data = sockets.recvfrom(1024)  # 一次接收1024字节
            print("接收完成")
            print("data recv: ", data)
            # data='##\x13\x00\x00\x00F,+70434,1030,\x08!!'
            # str = convertToMyStr(data)
            ues_ok, use_str = sanweiToMyStr(data[0])
            str = dataSplit2(use_str)
            if ues_ok and str[0] == "F":
                tanzhenRead = int(str[1]) / 1000.0
                lw1, sendStr = run(tanzhenRead, str[2], sockets, connect1=True)

                # s_str= "E,1;1,1,1,1,1,1,1,1;111111,2222222,3333333,4444444,5555555,666666,777777,8888888"
                s_str = sendStr
                print("send PLC", sendStr)
                sockets.sendto(sendSanwei(s_str), ("192.168.20.18", 19966))
                # sockets.sendto(sendSanwei(s_str), ("192.168.10.100", 12296))
                print("send PLC2", sendSanwei(s_str))
                print("结束")

        except ConnectionResetError:
            print("超时")
            sockets.close()
            sockets = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sockets.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sockets.bind(("192.168.10.232", 19967))  # 绑定服务器的ip和端口
            sockets.settimeout(10)
        except socket.timeout as e:
            print("超时")
            sockets.close()
            sockets = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sockets.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sockets.bind(("192.168.10.232", 19967))  # 绑定服务器的ip和端口
            sockets.settimeout(10)
        except Exception as e:
            # B3：任何单帧异常都不得终止进程。记日志后继续等下一帧。
            print("MAIN LOOP ERROR IS", e.__class__.__name__, e)
            writeErrorLog(e, "MAIN LOOP")
            time.sleep(0.5)
            continue


def convertToMyStr(a):
    b = str(a, encoding="utf-8")
    f1 = b.find("##")
    f2 = b.find('!!')
    c = b[f1 + 2:f2]
    d = c.split(",")
    print("recv convert: ", d)
    return d


def sanweiToMyStr(a):
    """解析上位机帧：[##][4字节小端长度][payload][1字节校验][!!]

    返回 (ok, payload_str)。长度/帧头/校验任一不符即返回 (False, 原因)，
    且本函数**永不向外抛异常**——避免单帧脏数据掀翻主循环（B2）。
    """
    try:
        if a is None:
            return False, "frame is None"
        if len(a) < MIN_FRAME_LEN:
            return False, "frame too short: %d < %d" % (len(a), MIN_FRAME_LEN)
        if a[0:2] != b"##":
            return False, "bad frame header: %r" % (a[0:2],)
        if a[-2:] != b"!!":
            return False, "bad frame tail: %r" % (a[-2:],)

        # 4字节长度 + payload + 1字节校验
        cutBytes = a[2:-2]
        if len(cutBytes) < 6:
            return False, "frame body too short: %d" % len(cutBytes)

        # 先判长度再 unpack，长度不对直接返回，不碰 struct（B2）
        bodyLen = struct.unpack('i', cutBytes[0:4])[0]
        if bodyLen != len(cutBytes):
            return False, "len mismatch: declared=%d actual=%d" % (bodyLen, len(cutBytes))

        ok2 = sumByte(cutBytes[:-1]) == cutBytes[-1:]
        if not ok2:
            return False, "checksum mismatch: expect=%r got=%r" % (sumByte(cutBytes[:-1]), cutBytes[-1:])

        use_str = cutBytes[4:-1].decode('ascii')
        print("use_str", use_str)
        return True, use_str
    except Exception as e:
        # 解码失败、struct 异常等一律降级为"收帧失败"
        return False, "parse error: %s: %s" % (e.__class__.__name__, e)


def data_get():
    """取数：从控制器 FileBrowser 下载 Example.csv 到本地缓存，再解析。

    改造说明（2026-11-02，用户反馈「解析这个文件时报 FileNotFoundError」）：
      原实现在下载失败 / 非 200 / 请求异常时**只 print 一下就继续往下走**，
      接着去 open() 本地缓存；缓存不存在就抛裸的 FileNotFoundError，
      现场看到的是「文件不存在」，而真正原因是「下载失败」，排查方向被带偏。
      另外原 requests 调用没有 timeout，控制器离线时会一直挂着。

      现在：
        1. 支持 LW_CSV_PATH 指向任意本地 CSV（离线复现单件数据，不走网络）；
        2. 下载加 timeout，写文件用 .part 中转，避免写一半留下坏缓存；
        3. 下载失败时：有可用缓存 → 明确告警「数据可能是上一件的」并继续；
           没有缓存 → 抛带原因的 RuntimeError（由 run() 兜底记 MEASURE FAILED）；
        4. 解析前校验文件存在且非空。
    """
    cache = os.path.join("D:\\lW_JianCe", "data_luowen", "Example.csv")
    env_csv = os.environ.get("LW_CSV_PATH")
    fileRoute = env_csv or cache

    if env_csv:
        print("data_get: 使用 LW_CSV_PATH 指定的本地文件 %s" % fileRoute)
    else:
        url = "http://192.168.10.76/FileBrowser/Download?Path=%2FDataLogs%2FExample.csv"
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
            'Referer': 'http://192.168.10.76/FileBrowser/'
        }
        auth = HTTPBasicAuth('admin', '123456')  # 替换为实际账号密码

        err = None
        try:
            with requests.Session() as session:
                session.auth = auth
                response = session.get(url, headers=headers,
                                       allow_redirects=True, timeout=10)
            if response.status_code == 200 and response.content:
                part = cache + ".part"
                with open(part, "wb") as f:
                    f.write(response.content)
                if os.path.exists(cache):
                    os.remove(cache)
                os.rename(part, cache)
                print("文件下载成功！%d 字节" % len(response.content))
            else:
                err = "HTTP %s，内容 %d 字节（可能认证失败或权限不足）" % (
                    response.status_code, len(response.content or b""))
        except requests.RequestException as e:
            err = "请求异常 %s: %s" % (e.__class__.__name__, e)

        if err:
            if os.path.isfile(cache) and os.path.getsize(cache) > 0:
                print("data_get: 下载失败（%s）；改用本地缓存 %s（%d 字节）"
                      "—— 注意这可能仍是上一件的旧数据！"
                      % (err, cache, os.path.getsize(cache)))
            else:
                raise RuntimeError(
                    "data_get: 下载失败（%s），且本地无可用缓存 %s。"
                    "请检查控制器 192.168.10.76 是否在线、admin 口令是否正确、"
                    "/DataLogs/Example.csv 是否存在；或用环境变量 LW_CSV_PATH "
                    "指定一个本地 CSV 做离线复现。" % (err, cache))

    if not os.path.isfile(fileRoute):
        raise RuntimeError("data_get: 数据文件不存在 %s" % fileRoute)
    if os.path.getsize(fileRoute) <= 0:
        raise RuntimeError("data_get: 数据文件为空 %s" % fileRoute)

    ServoToMM = 100.0
    ReadToMM = 10000.0
    x_data = []
    y_data = []

    fisrt = True
    x_f = 0
    List_Data = []
    with open(fileRoute, "r", encoding="utf-8", errors="replace") as fh:
        for row in csv.reader(fh):
            if len(row) > 1 and row[1] != '':
                List_Data.append(row[1].split(","))

    for item in List_Data:
        sl = item[0].split(";")
        if len(sl) < 2:
            continue
        ok1, num = convertToNum(sl[1])
        if ok1 and num > -999998:
            if fisrt:
                fisrt = False
                x_f = float(sl[0])
            x_data.append(abs(float(sl[0]) - x_f) / ServoToMM)
            y_data.append(num / ReadToMM)

    return x_data, y_data


def convertToNum(str):
    try:
        num = float(str)
        return True, num
    except Exception:
        return False, 0


def data_legacyPeakTrough(x_data, y_data, distance):
    """改造前的原始峰值检测：**逐字节保留**，作为默认路径与回退路径。

    语义（不要"顺手修"）：
      - distance 形参是 **mm**（现场 jianju=1.6），这里先扫描 x_data 把它换算成
        **点数** index，再作为 find_peaks 的 distance（点）。
      - 只传 distance，**不传 prominence** → 噪声小峰也会被当峰（P1-1 真实缺陷）。
    保留这个函数的意义：默认关闭开关时，主路径调用的就是它，
    任何"稳健化"改动都不可能改变现场基线峰谷列表。
    """
    index = 0
    for i in range(len(x_data)):
        if abs(x_data[i] - x_data[0]) < distance:
            index = i

    # print ("data_find distance index ",index)
    y_invert = []
    for i in range(len(y_data)):
        y_invert.append(-y_data[i])

    num_peak_3 = signal.find_peaks(y_data, distance=index)  # distance表极大值点的距离至少大于等于10个水平单位
    num_trough_3 = signal.find_peaks(y_invert, distance=index)  # distance表极大值点的距离至少大于等于10个水平单位

    return num_peak_3[0], num_trough_3[0]


# ---- 「引入段」裁剪 + 基准大径读数稳健化（C 方案）----
# 背景（11.3 现场 7 份同一产品重复测量）：
#   扫描起点到激光真正落到螺纹上之间有一段「引入段」，y 从基准面一路降到比牙底
#   还深。这一段没有任何真实牙顶，却会产生按数组位置排在最前面的伪极大/伪极小。
#   改造前 getLuoShuiping 的 fnum 取的是「顶点数组里最靠前的 3 个峰」，于是这 3 个
#   位置是引入段的伪峰还是真牙顶，完全取决于起点几微米的抖动：
#     实测把第 6 份的第 2 个采样点抬高 10μm，首峰下标 63 -> 1，fnum 差 0.52mm，
#   上报大径从 97.61 跳到 98.64（跳变 1.04mm）。同一产品 7 份的大径极差 2.27mm。
#   改成「先裁引入段 + fnum 取全部牙顶读数的中位数」后，7 份极差：
#     大径 2.2733 -> 0.0119、小径 1.1428 -> 0.0097、中径 0.7152 -> 0.0086、
#     牙高差 0.6154 -> 0.0058（螺距不变）。
# 回退：设 LW_LEGACY_FNUM=1 → 引入段不裁、fnum 回到「前 3 峰均值」，行为与改造前逐字一致。
LW_LEGACY_FNUM = "LW_LEGACY_FNUM"


def leadInTrimIndex(y_data):
    """返回「引入段」结束的下标 k：y_data[k:] 才是真正落在螺纹上的轮廓。

    判据（自适应，不写死任何毫米阈值，换传感器/换产品都不用重调）：
      1. med = 全段中位数。螺纹占绝大多数采样点，所以 med 落在牙顶与牙底之间，
         可视为「轮廓主体」的中心；
      2. 引入段是从螺纹外的基准面一路走进去的，所以它必然在 med 的**另一侧**——
         起点 y[0] 在 med 的哪一侧，就找「第一次越到另一侧」的点作为 k。
      3. 起点还必须**高（低）出螺纹自身的牙顶（牙底）水平**才算是零件外：
         用 y_data 的 95 分位当作「牙顶带」，起点若没有越过它，说明扫描是从牙顶
         正上方开始的，本来就没有引入段，不该裁。
    为什么不用「离 med 更远的那一侧」：牙底比牙顶离 med 更远，那样算出来的是
    「牙底侧」，而起点就在那一侧，于是 k 恒为 0、裁剪永不生效（实测踩过）。
    y 的正负号约定不影响本判据；把整条轮廓取负，k 不变。
    """
    if not y_data or len(y_data) < 8:
        return 0
    n = len(y_data)
    med = float(np.median(y_data))
    go_low = y_data[0] > med

    if y_data[0] == med:
        return 0
    # 起点是否已在零件外（越过了螺纹牙顶/牙底那一带）
    edge = float(np.percentile(y_data, 95 if go_low else 5))
    if go_low:
        if not (y_data[0] > edge):
            return 0
    else:
        if not (y_data[0] < edge):
            return 0

    k = 0
    for i in range(n):
        v = y_data[i]
        if (v < med) if go_low else (v > med):
            k = i
            break
    if k <= 0:
        return 0

    # 越过中位数只是走到牙顶与牙底之间，引入段往往还要继续下探到牙底水平才真正
    # 进入螺纹。所以沿原方向延伸，直到反向为止——切在「初始下坡的尽头」而不是
    # 「中位线」上。真实 11.3 数据这一段只多走约 10 点；下坡更陡时能多切几十点，
    # 避免把零件外的基准面留在数据里。
    j = k
    if go_low:
        while j + 1 < n and y_data[j + 1] <= y_data[j]:
            j += 1
    else:
        while j + 1 < n and y_data[j + 1] >= y_data[j]:
            j += 1
    k = j + 1

    # 护栏：判据不适用时一律不裁（宁可走旧行为，也不让裁剪改变正常数据）
    #   k>=n//3     越界点太靠后 → 更像是整条轮廓倾斜，不是引入段
    #   n-k<n//3    裁完剩的点太少 → 不安全
    #   落差不够    引入段的最大下探不足全量程的 30% → 只是启停抖动，不值得裁
    #               （11.3 实测真实引入段落差是全量程的 53%~57%，余量充足）
    if k >= n // 3 or (n - k) < n // 3:
        return 0
    y_rng = float(np.max(y_data)) - float(np.min(y_data))
    # 只看引入段本体 y[:k]：y[k] 已经是回到螺纹上的那个点，把它算进来会让
    # 「斜坡底 → 第一个牙顶」这个真实的大跳变被误判成毛刺（合成用例踩过）。
    span = y_data[:k]
    if not span:
        return 0
    # 用「下探到最深/最高的那一点」量落差，而不是用 y_data[k-1]：后者可能已经
    # 开始回抬，拿它算落差会低估。
    drop = max([abs(v - span[0]) for v in span])
    if y_rng <= 0 or drop < y_rng * 0.3:
        return 0

    # 落差还得是「平滑走完」的：真实引入段是一段连续下坡，单步最大落差只占总落差
    # 的百分之十几；起点一个孤立的毛刺则是一步跳到底（占总落差近 100%）。没有这条，
    # 起点一个点的高频毛刺就会把第一个完整的齿当成引入段裁掉。
    steps = [abs(span[i + 1] - span[i]) for i in range(len(span) - 1)]
    if drop > 0 and steps and max(steps) > drop * 0.5:
        return 0
    return k


def peaksConfig():
    """读峰值检测稳健化（P11）开关。**默认真值全关** → 走 legacy 分支。

    只用环境变量，不依赖 config.ini / luowen_config，因为：
      - 现场是 PyInstaller 单文件，改环境变量即可开关，无需重新打包；
      - luowen_config 的环境变量只覆盖已在 DEFAULTS 里声明的键，
        新增 peaks.* 键要动 luowen_config.py（不在本次改动范围）。
    回退方式：删掉这些环境变量（或设 LW_PEAKS_ENABLE=0），行为立刻恢复改造前。

    返回 dict：
      enable   bool   总开关，默认 False
      prom_mm  float  **物理** prominence 下限（y 的 mm 工程量），默认 0.0=不限
      prom_frac float 备选：按 (ymax-ymin) 的比例给阈值，默认 0.0=不限
      pitch_mm float  物理螺距（mm），>0 时用 luowen_core.pitch_to_distance 重新换算
                      distance；默认 0.0=继续用 legacy 的扫描值（不改峰间距口径）

    安全上限（t8 / 复核 finding F1）：prom_mm 与 prom_frac 都只接受 <= PEAKS_PROM_MAX。
    实测 0.05~0.10mm 是有效区间，而不设上限时 0.9~1.3mm 会把峰谷压到 2~4 个，
    下游 data_luowen / getLuoShuiping 直接 IndexError / UnboundLocalError，
    异常被兜底吞成 "E,0;0,..." → 现场表现为"莫名全 NG"且无告警。
    超过上限时这里直接判为不启用（整条走 legacy，等同关态），并打一行明确告警。

    安全上限（t12 / 复核 finding F3b）：pitch_mm 只接受 <= PEAKS_PITCH_MAX（1.5mm）。
    实测 1.5mm 5/5 安全，1.7/1.8 形态已漂，1.9mm 起崩、2.0mm（M2 标准螺距）3/5 崩、
    2.5mm 5/5 全崩。超限同样整条退回 legacy 并告警，不再让现场靠"别填太大"的口头约定。
    """
    enable = envBool(PEAKS_ENV_ENABLE, False)
    prom_mm = envFloat(PEAKS_ENV_PROM_MM, 0.0)
    prom_frac = envFloat(PEAKS_ENV_PROM_FRAC, 0.0)
    pitch_mm = envFloat(PEAKS_ENV_PITCH_MM, 0.0)
    if prom_mm > PEAKS_PROM_MAX:
        print("peaksConfig: prom_mm=%.4f 超过安全上限 %.1fmm，本次忽略 prominence（退回 legacy 语义）"
              % (prom_mm, PEAKS_PROM_MAX))
        enable = False
    if prom_frac > PEAKS_PROM_MAX:
        print("peaksConfig: prom_frac=%.4f 超过安全上限 %.1f，本次忽略 prominence（退回 legacy 语义）"
              % (prom_frac, PEAKS_PROM_MAX))
        enable = False
    if pitch_mm > PEAKS_PITCH_MAX:
        print("peaksConfig: pitch_mm=%.4f 超过安全上限 %.1fmm，本次忽略 pitch 换算（退回 legacy 语义）"
              % (pitch_mm, PEAKS_PITCH_MAX))
        enable = False
    return {
        "enable": enable,
        "prom_mm": prom_mm,
        "prom_frac": prom_frac,
        "pitch_mm": pitch_mm,
    }


def envFloat(name, default):
    """读浮点环境变量；缺失/空/非法一律退回 default（绝不让配置炸掉测量）。"""
    raw = os.environ.get(name, "")
    if raw is None or str(raw).strip() == "":
        return default
    ok, num = convertToNum(str(raw).strip())
    if not ok:
        print("peaksConfig: bad %s=%r, use %r" % (name, raw, default))
        return default
    return float(num)


def envBool(name, default):
    """读布尔环境变量；1/true/yes/on/y/t 为真，其余假。"""
    raw = os.environ.get(name, "")
    if raw is None or str(raw).strip() == "":
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on", "y", "t")


def flankAngleStats(transition):
    """从 lw.transition（5 条牙侧线的 10 个端点）算 4 组相邻牙侧内角的统计量。

    口径与 luowen_measure._flank_diagnostics 完全一致（同一批端点、同一换算），
    只是把结果搬到生产 main.py 路径；不改任何判定，不改 PLC 报文。

    transition = [plotx, ploty]，按索引 2i/2i+1 配对成第 i 条线：
      p1..p5，倾角 incline_from_slope(dy/dx)，
      相邻两条 → 内角 v = v_angle_from_inclines(左倾, 右倾) = 180 - (左 + 右)。

    返回 dict：{"n","mean","min","max","range","std","angles","inclines"}；
    取不到数据时 n=0 且其余为 None（不抛异常）。
    """
    empty = {"n": 0, "mean": None, "min": None, "max": None,
             "range": None, "std": None, "angles": [], "inclines": []}
    try:
        import luowen_core
        tr = transition
        if not tr or len(tr) < 2:
            return empty
        px, py = tr[0], tr[1]
        n_line = min(len(px), len(py)) // 2
        if n_line < 2:
            return empty
        inclines = []
        for i in range(n_line):
            dx = float(px[2 * i + 1]) - float(px[2 * i])
            dy = float(py[2 * i + 1]) - float(py[2 * i])
            if abs(dx) < 1e-12:
                continue
            inclines.append(luowen_core.incline_from_slope(dy / dx))
        angles = []
        for i in range(len(inclines) - 1):
            va = luowen_core.v_angle_from_inclines(inclines[i], inclines[i + 1])
            if va is not None:
                angles.append(va)
        st = luowen_core.angle_stats(angles)
        st["angles"] = [round(v, 4) for v in angles]
        st["inclines"] = [round(v, 4) for v in inclines if v is not None]
        return st
    except Exception as e:
        writeErrorLog(e, "JIAJIAO MULTI")
        return empty


def fitLineHuber(x_data, y_data, tag="PEAK"):
    """大径/中径基准线拟合（P2-1 Huber 稳健化）。**返回值形状与 np.polyfit(x, y, 1) 一致**。

    默认（未设 LW_HUBER_ENABLE）→ 原样调用 np.polyfit，逐字节等价，可随时回退。
    打开 → 先 luowen_core.huber_fit_line；只有返回 ok 为真才用它的 slope/intercept，
           否则（numpy 缺失、点数不足、NaN、全等 x 等）记日志后**回退 np.polyfit**，
           绝不中断测量（B1）。

    huber_fit_line 内部有「干净数据门控」：没有硬离群点时直接给 OLS 解，
    所以打开开关后干净件的结果与 polyfit 基本一致，只有真的存在飞点才会变。

    返回：list/ndarray，可用 [0]（斜率）/ [1]（截距）索引，供下游 hrLine 计算原样使用。
    """
    if not envBool(HUBER_ENV_ENABLE, False):
        return np.polyfit(x_data, y_data, 1)
    try:
        import luowen_core
        r = luowen_core.huber_fit_line(x_data, y_data)
        if r.get("ok"):
            used = 1 if r.get("robust_used") else 0
            slope = float(r["slope"])
            s_ols = r.get("slope_ols")
            # 收敛诊断（t8）：conv/iters/u_ols/u_final/stalled 一律 .get + 默认值，
            # 因为 luowen_core 是否已带上这几个键由另一条任务线决定（只增不改），
            # 两边落地顺序都不确定，缺键时打 -1 表示"该版本未提供"，绝不让 None 进 %.3f。
            conv = int(r.get("converged", 0) or 0)
            iters = int(r.get("n_iter", 0) or 0)
            stalled = 1 if r.get("stalled") else 0
            u_ols = r.get("u_max_ols")
            u_fin = r.get("u_max_final")
            u_ols = -1.0 if u_ols is None else float(u_ols)
            u_fin = -1.0 if u_fin is None else float(u_fin)
            if s_ols is None:
                print("huber_origin: tag=%s n=%s used=%d conv=%d iters=%d stalled=%d"
                      " u_ols=%.3f u_final=%.3f slope_ols=None slope_huber=%.9f d_slope=None"
                      % (tag, r.get("n"), used, conv, iters, stalled, u_ols, u_fin, slope))
            else:
                print("huber_origin: tag=%s n=%s used=%d conv=%d iters=%d stalled=%d"
                      " u_ols=%.3f u_final=%.3f slope_ols=%.9f slope_huber=%.9f d_slope=%.3e"
                      % (tag, r.get("n"), used, conv, iters, stalled, u_ols, u_fin,
                         float(s_ols), slope, slope - float(s_ols)))
            if used:
                # 确实存在硬离群点 → 用稳健解。这是开关打开后**唯一**会改数值的分支。
                return [slope, float(r["intercept"])]
            # 干净数据门控（used=0）：数据里没有值得抵抗的点，huber 的 slope 就是 OLS 解，
            # 两者只差 1e-15 的内部加权路径。这里直接走 np.polyfit，
            # 保证「打开开关但数据干净 → 结果与关闭态逐位相同」，现场 A/B 时零噪声。
            return np.polyfit(x_data, y_data, 1)
        print("huber_origin: tag=%s n=%s ok=0 reason=%s, fallback polyfit"
              % (tag, r.get("n"), r.get("reason")))
        return np.polyfit(x_data, y_data, 1)
    except Exception as e:
        writeErrorLog(e, "HUBER")
        print("fitLineHuber: huber failed, fallback to polyfit:", e.__class__.__name__, e)
        return np.polyfit(x_data, y_data, 1)


def peaksStructureOk(peaks, troughs, need):
    """稳健分支的结构不变式校验（t8 / 复核 finding F1 的兜底闸门）。

    返回 (ok, reason)。ok 为 False 时调用方必须退回 legacy —— 这是为了让「阈值调大 →
    峰谷只剩 2~3 个 → 下游 data_luowen 越界 / getLuoShuiping 变量未定义」变成
    「本次降级、结果照旧」，而不是一条被兜底吞掉的 E,0;0,... NG。

    校验项与依据（都来自实测 5 份现场 CSV，不是拍脑袋）：
      a) 数量下限：len(peaks) >= need 且 len(troughs) >= need。
         Algrm_Luowen.LuoJiajiao 硬取 num_peak_3[0..2] / num_trough_3[0..2]（3 对），
         data_luowen 还要 num_trough_3[midTrough + cutLen]（cutLen = numL），
         getLuoShuiping 还要 original_PT[0][stIndex_p:-1] 非空。
         实测危险档位（prom_mm 1.00~1.30）峰谷只剩 0~3 个，这条一条就全拦下。
      b) 升序：两表都必须严格递增，否则 iBetween / 切片语义全部失效。
      c) 同列表连击 <= 3：**不能要求严格交替**。实测安全区间 0.05mm 下
         Example(3) 起始段是「谷谷谷」连击（扫描起点螺纹还没稳定）、
         Example(4)(1) 中段有「谷谷」连击（缺齿）、XY 数据中段有「峰峰谷谷」，
         严格交替会让这些**正常且已验证可用**的结果被误降级。
         放宽到 3 仍能拦住「同侧扎堆」的病态结果。
      d) 前 3 个峰各自都能找到「其后的谷」：data_cut / getLuoShuiping 的配对逻辑是
         j = iBetween(troughs, peaks[i]) 再取 troughs[j]、troughs[j+1]；
         若某个峰在所有谷之后，iBetween 会静默返回 0，把峰配到最前面两个谷，
         算出来的径差没有物理意义（不崩，但结果错）。只查前 3 个是因为
         上报只用到前 3 个峰（XDaJinData），末峰超出末谷是 XY 数据的正常形态，
         不能因此降级（实测 XY 末峰 855 > 末谷 845）。
    """
    if need < 3:
        need = 3
    if len(peaks) < need or len(troughs) < need:
        return False, "count peaks=%d troughs=%d need=%d" % (len(peaks), len(troughs), need)

    for i in range(1, len(peaks)):
        if peaks[i] <= peaks[i - 1]:
            return False, "peaks not ascending at i=%d" % i
    for i in range(1, len(troughs)):
        if troughs[i] <= troughs[i - 1]:
            return False, "troughs not ascending at i=%d" % i

    merged = [(peaks[i], 0) for i in range(len(peaks))] + [(troughs[i], 1) for i in range(len(troughs))]
    merged.sort()
    run = 1
    for i in range(1, len(merged)):
        if merged[i][1] == merged[i - 1][1]:
            run = run + 1
            if run > 3:
                return False, "same-kind run=%d at index=%d" % (run, merged[i][0])
        else:
            run = 1

    last_trough = troughs[len(troughs) - 1]
    for i in range(min(3, len(peaks))):
        if peaks[i] >= last_trough:
            return False, "peak[%d]=%d has no following trough (last=%d)" % (i, peaks[i], last_trough)

    return True, "ok"


def _periodic_thread_extrema(x_data, y_data, pitch_mm):
    """在明显长引入段的轮廓上，用物理 x 距离和突出度找真实牙列。

    legacy 的 ``distance`` 是按扫描开头的点密度换成一个固定点数；当 x 采样不均匀
    时，后段真实牙距会被这个点数误杀。这里先不设点距，用 prominence 找候选，再
    按 x 的毫米距离去除同类近邻。只有检测到「长平台/斜坡 + 至少 6 个强周期」时
    才启用，普通历史件仍走 legacy，避免扩大回归影响面。
    """
    if len(x_data) != len(y_data) or len(x_data) < 20:
        return None
    try:
        x = np.asarray(x_data, dtype=float)
        y = np.asarray(y_data, dtype=float)
        if (not np.all(np.isfinite(x)) or not np.all(np.isfinite(y))
                or np.any(np.diff(x) < 0.0)):
            return None
        span_x = float(x[-1] - x[0])
        span_y = float(np.max(y) - np.min(y))
        pitch = float(pitch_mm)
        if not np.isfinite(pitch) or span_x <= 0.0 or span_y <= 0.0 or pitch <= 0.0:
            return None
        seed = max(0.01, span_y * 0.02)
        p, pprop = signal.find_peaks(y, prominence=seed)
        t, tprop = signal.find_peaks(-y, prominence=seed)
        if len(p) < 6 or len(t) < 6:
            return None
        all_prom = np.concatenate((pprop["prominences"], tprop["prominences"]))
        arr = np.sort(all_prom)
        split = _otsuClassThreshold(arr) if len(arr) >= 2 else float(arr[0])
        strong = arr[arr > split]
        if len(strong) == 0:
            strong = arr[len(arr) // 2:]
        tooth_depth = float(np.median(strong))
        # 峰用完整牙深确认牙顶，排除引入坡上的半齿凸起；谷保留较低突出度
        # 门限，末端之后的回升可能很短，但它仍然是真实牙底。判据只使用相对
        # 高差，不能由 x 的绝对原点或调用方是否裁剪来决定阈值。
        peak_threshold = max(seed, 0.7 * tooth_depth)
        trough_threshold = max(seed, 0.4 * tooth_depth)
        p_mask = pprop["prominences"] >= peak_threshold
        t_mask = tprop["prominences"] >= trough_threshold
        p = p[p_mask]
        t = t[t_mask]
        if len(p) < 6 or len(t) < 6:
            return None

        # 保留引入段形态闸门；短引入实测首牙占全长 14.49%，15% 会误退 legacy。
        # 后面仍须通过物理间距及至少 6 个连续周期的校验。
        if float(x[int(p[0])] - x[0]) < span_x * 0.14:
            return None

        def x_spaced(indices, prominences):
            order = np.argsort(indices)
            kept = []
            kept_prom = []
            min_gap = max(0.4 * pitch, 4.0 * float(np.median(np.diff(x))))
            for oi in order:
                idx = int(indices[oi])
                prom = float(prominences[oi])
                if kept and x[idx] - x[kept[-1]] < min_gap:
                    if prom > kept_prom[-1]:
                        kept[-1] = idx
                        kept_prom[-1] = prom
                else:
                    kept.append(idx)
                    kept_prom.append(prom)
            return np.asarray(kept, dtype=int)

        p = x_spaced(p, pprop["prominences"][p_mask])
        t = x_spaced(t, tprop["prominences"][t_mask])
        if len(p) < 6 or len(t) < 6:
            return None
        # 引入坡尽头也可能有很深的谷；只有牙列内（第一真峰之后）的谷才可配牙。
        t = t[t > p[0]]
        if len(t) < 5:
            return None
        # 候选必须组成连续交替的牙列，不能只凭数量把分散的凸起当周期。
        merged = sorted([(int(i), 1) for i in p] + [(int(i), -1) for i in t])
        if any(a[1] == b[1] for a, b in zip(merged, merged[1:])):
            return None
        gaps = np.diff(x[p])
        typical_gap = float(np.median(gaps))
        if typical_gap <= 0 or np.any(gaps < typical_gap * 0.5) or np.any(gaps > typical_gap * 1.8):
            return None
        return p, t
    except Exception:
        return None


def _suppress_crest_dent_troughs(x_data, y_data, peaks, troughs, pitch_mm):
    """去掉紧邻牙顶、突出度远小于实际牙深的局部小凹陷谷。

    峰谷仍按 legacy 各自独立检出；仅当某谷同时满足「距任一峰 <= 0.2 螺距」和
    「prominence <= 当前轮廓中位牙深的 5%」才视为牙顶平台凹陷。双条件避免仅凭
    浅槽或不完整首尾牙就删除真实谷。
    """
    if len(peaks) == 0 or len(troughs) == 0 or len(x_data) != len(y_data):
        return peaks, troughs
    try:
        pitch = float(pitch_mm)
        if pitch <= 0.0:
            return peaks, troughs
        peak_values = [float(y_data[int(i)]) for i in peaks]
        trough_values = [float(y_data[int(i)]) for i in troughs]
        tooth_depth = float(np.median(peak_values) - np.median(trough_values))
        if tooth_depth <= 0.0:
            return peaks, troughs

        # scipy 的 prominence 在反相信号上即为谷的真实突出度（mm）。
        inverted = [-float(v) for v in y_data]
        prominences = signal.peak_prominences(inverted, troughs)[0]
        max_distance = 0.2 * pitch
        max_prominence = 0.05 * tooth_depth
        kept = []
        for trough, prominence in zip(troughs, prominences):
            ti = int(trough)
            near_peak = min(abs(float(x_data[ti]) - float(x_data[int(pi)]))
                            for pi in peaks)
            if near_peak <= max_distance and float(prominence) <= max_prominence:
                continue
            kept.append(ti)
        if not kept:
            return peaks, troughs
        return peaks, np.asarray(kept, dtype=getattr(troughs, "dtype", int))
    except Exception:
        # 过滤只是抑制明显的牙顶毛刺，任何异常都保留原 legacy 峰谷表。
        return peaks, troughs


def data_findPeakTrough(x_data, y_data, distance, options=None):
    """峰值/谷值检测（P11 稳健化入口）。**签名与返回类型对调用方不变**。

    默认（稳健开关关闭）先尝试长引入段周期牙列识别；不满足周期形态时沿用 legacy，
    并只过滤满足「紧邻牙顶且突出度极小」双条件的平台凹陷谷。
    显式打开 LW_PEAKS_ENABLE=1 时仍走原有稳健分支。

    默认增强路径按实际 x 坐标（mm）和 y 突出度识别周期，不把采样起点的点密度
    外推到整条扫描；只有通过周期结构闸门的轮廓才取代 legacy 结果，避免普通
    历史件被误切。显式稳健分支的异常/空结果回退策略保持既有行为。
    """
    # options 只承载「调用方补充的参数」（如 min_count），开关与阈值仍一律从环境读；
    # 两者合并，options 覆盖同名键。这样即使调用方传了 options，也照样能靠
    # LW_PEAKS_* 打开/关闭稳健分支（关态仍然逐下标等价）。
    opt = peaksConfig()
    if options:
        for k in options:
            opt[k] = options[k]
    if not opt.get("enable"):
        periodic = _periodic_thread_extrema(x_data, y_data, distance)
        if periodic is not None:
            return periodic
        peaks, troughs = data_legacyPeakTrough(x_data, y_data, distance)
        return _suppress_crest_dent_troughs(x_data, y_data, peaks, troughs, distance)

    try:
        import luowen_core
    except ImportError as e:
        # 打包环境缺模块 → 退回改造前行为，测量继续（B1：不能因为增强功能停工）
        writeErrorLog(e, "PEAKS CONFIG")
        print("data_findPeakTrough: luowen_core missing, fallback to legacy")
        return data_legacyPeakTrough(x_data, y_data, distance)

    try:
        n = len(y_data or [])
        if n < 3:
            return data_legacyPeakTrough(x_data, y_data, distance)

        # ---- distance：默认沿用 legacy 的扫描口径，只有显式给 pitch_mm 才换算 ----
        pitch_mm = float(opt.get("pitch_mm") or 0.0)
        if pitch_mm > 0.0:
            dist_pts = luowen_core.pitch_to_distance(x_data, pitch_mm)
        else:
            dist_pts = 0
            for i in range(len(x_data)):
                if abs(x_data[i] - x_data[0]) < distance:
                    dist_pts = i
            if dist_pts <= 0:
                dist_pts = 1

        # ---- prominence：物理 mm 优先，其次按 span 比例，都没有则不限 ----
        prom_mm = float(opt.get("prom_mm") or 0.0)
        prom_frac = float(opt.get("prom_frac") or 0.0)
        if prom_mm > 0.0:
            lo = min(y_data)
            hi = max(y_data)
            span = hi - lo
            if span > 0.0:
                # 折回 frac 让 find_peaks_safe 内部的 prominence_of 还原成同一个 mm 值
                prom_frac = prom_mm / span
        prom_frac = prom_frac if prom_frac > 0.0 else 0.0

        peaks, troughs = luowen_core.find_peaks_safe(y_data, distance=dist_pts, prom_frac=prom_frac)
        if not peaks or not troughs:
            print("data_findPeakTrough: robust detect empty (dist=%s prom_frac=%.6f), fallback to legacy"
                  % (dist_pts, prom_frac))
            return data_legacyPeakTrough(x_data, y_data, distance)
        print("data_findPeakTrough: robust dist=%d prom_frac=%.6f (%.4fmm) peaks=%d troughs=%d"
              % (dist_pts, prom_frac, prom_frac * (max(y_data) - min(y_data)), len(peaks), len(troughs)))

        # ---- t8 / 复核 finding F1：结构不变式闸门 ----
        # 数量不够或峰谷分布病态时，下游不是崩（data_luowen 越界、getLuoShuiping 变量
        # 未定义）就是静默算错（iBetween 找不到就返回 0，把峰配到最前两个谷）。
        # 这两种后果在现场都表现为「莫名全 NG」，比降级严重得多，所以宁可直接退 legacy。
        need = PEAKS_MIN_COUNT
        try:
            need = int(opt.get("min_count") or PEAKS_MIN_COUNT)
        except (TypeError, ValueError):
            need = PEAKS_MIN_COUNT
        ok, why = peaksStructureOk(peaks, troughs, need)
        if not ok:
            print("data_findPeakTrough: robust structure invalid (%s), fallback to legacy" % why)
            return data_legacyPeakTrough(x_data, y_data, distance)
        return peaks, troughs
    except Exception as e:
        writeErrorLog(e, "PEAKS ROBUST")
        print("data_findPeakTrough: robust path failed, fallback to legacy:", e.__class__.__name__, e)
        return data_legacyPeakTrough(x_data, y_data, distance)


def data_cut3(x_data, y_data, upD, downD):
    x_new = []
    y_new = []

    for i in range(len(x_data)):
        if x_data[i] > upD and x_data[i] < downD:
            x_new.append(x_data[i])
            y_new.append(y_data[i])

    return x_new, y_new


def _otsuClassThreshold(values):
    """二类 Otsu：返回升序 values 上类间方差最大处的阈值（相邻样本中点）。

    纯 numpy 实现，不新增第三方依赖；values 需已升序且长度 >= 2。
    全部样本相等时返回该水平（上类为空，由调用方兜底）。
    """
    n = len(values)
    total = float(values.sum())
    best_t = values[0]
    best_score = -1.0
    csum = 0.0
    for k in range(n - 1):
        csum += values[k]
        w0 = k + 1
        w1 = n - w0
        m0 = csum / w0
        m1 = (total - csum) / w1
        score = w0 * w1 * (m0 - m1) ** 2
        if score > best_score:
            best_score = score
            best_t = (values[k] + values[k + 1]) / 2.0
    return best_t


def measuredLuoGao(lw):
    """按本件实测牙高算门限基准 H（替代原先的 jianju * 0.8）。

    样本口径：对每个峰 p 取其前后两个谷 troughs[j] / troughs[j+1]，
    a1 = y[p] - y[troughs[j]]、a2 = y[p] - y[troughs[j+1]]，
    仅当 a1 > 0 且 a2 > 0 时收 min(a1, a2)（比只看 a1 保守，且与命中判据同构）。
    >= 2 个样本走二类 Otsu 取上类中位数；上类为空时取 amps[len//2:] 的中位数。

    返回 (H, 样本数)。注意 H 是「当前 jianju 下的实测牙高」，jianju 一变 H 也变。
    """
    peaks = lw.original_PT[0]
    troughs = lw.original_PT[1]
    ys = lw.original_data[1]
    amps = []
    if len(troughs) >= 2:
        for i in range(len(peaks)):
            p = peaks[i]
            if p < troughs[0] or p > troughs[-1]:
                continue
            j = iBetween(troughs, p)
            if j + 1 >= len(troughs):
                continue
            a1 = ys[p] - ys[troughs[j]]
            a2 = ys[p] - ys[troughs[j + 1]]
            if a1 > 0 and a2 > 0:
                amps.append(min(a1, a2))
    nAmp = len(amps)
    if nAmp == 0:
        raise ValueError("data_cut: 实测牙高样本为空（峰 %d 谷 %d），牙型几何不成立"
                         % (len(peaks), len(troughs)))
    if nAmp == 1:
        H = float(amps[0])
        print("data_cut: 实测牙高只有 1 个样本，H=%.4f 置信度低" % H)
    else:
        arr = np.sort(np.asarray(amps, dtype=float))
        upper = arr[arr > _otsuClassThreshold(arr)]
        if len(upper) == 0:
            upper = arr[len(arr) // 2:]
        H = float(np.median(upper))
    if not (H > 0):
        raise ValueError("data_cut: 实测牙高 H=%.6f 非正（样本 %d），牙型几何不成立" % (H, nAmp))
    return H, nAmp


def data_cut(x_data, y_data, upD, lw):
    """选出螺纹区切片起点，返回 (x_cut, y_cut)。

    只切 x/y 二元组；周期分支由下游平移已识别峰谷表，legacy 分支再重算。
    iBetween 不动（getLuoShuiping 仍依赖它返回 0 的兜底语义）。
    门限改用本件实测牙高 H（见 measuredLuoGao），带宽系数仍是 0.4 / 1.6。
    """
    peaks = lw.original_PT[0]
    troughs = lw.original_PT[1]
    ys = lw.original_data[1]
    H, nAmp = measuredLuoGao(lw)
    lo = H * 0.4
    hi = H * 1.6

    hit_i = None
    hit_j = None
    for i in range(len(peaks)):
        p = peaks[i]
        # 峰在谷表之外时 iBetween 会返回 0，等于错配到第 0 个谷、算出假牙高，必须跳过。
        if p < troughs[0] or p > troughs[-1]:
            continue
        j = iBetween(troughs, p)
        if j + 1 >= len(troughs):
            continue
        ptk_1 = ys[p]
        tk_1 = ys[troughs[j]]
        tk_2 = ys[troughs[j + 1]]
        if lo < (ptk_1 - tk_1) < hi and lo < (ptk_1 - tk_2) < hi:
            hit_i = i
            hit_j = j
            break

    if hit_i is None:
        # 2026-12-15 放宽口径：门限带内无命中时不再直接报错，改成取「离 H 最近」的
        # 有效峰作为切片起点（只提示一行）。仍优先保证峰/谷配对下标合法。
        _fallback = None
        _fallback_d = None
        for i in range(len(peaks)):
            p = peaks[i]
            if p < troughs[0] or p > troughs[-1]:
                continue
            j = iBetween(troughs, p)
            if j + 1 >= len(troughs):
                continue
            a1 = ys[p] - ys[troughs[j]]
            a2 = ys[p] - ys[troughs[j + 1]]
            if a1 <= 0 or a2 <= 0:
                continue
            d = abs((a1 + a2) * 0.5 - H)
            if _fallback_d is None or d < _fallback_d:
                _fallback = (i, j, a1, a2)
                _fallback_d = d
        if _fallback is None:
            raise ValueError("data_cut: 牙高门限 %.4f~%.4f 在 %d 个峰上无命中"
                             "（H=%.4f，样本 %d，jianju=%.4f）"
                             % (lo, hi, len(peaks), H, nAmp, lw.para[0]))
        hit_i, hit_j, _a1, _a2 = _fallback
        print("data_cut: 门限 %.4f~%.4f 无命中，改取最近有效峰 i=%d j=%d"
              "（H=%.4f，a1=%.4f，a2=%.4f，样本 %d）"
              % (lo, hi, hit_i, hit_j, H, _a1, _a2, nAmp))

    # 先钳位，再校验可消费性：钳到表尾会让下游拿到过短切片。
    st_p = min(max(hit_i + upD - 1, 0), len(peaks) - 1)
    st_t = min(max(hit_j + upD - 1, 0), len(troughs) - 1)
    if len(peaks) - st_p < 2 or len(troughs) - st_t < 2:
        raise ValueError("data_cut: 钳位后切片不足（st_p=%d st_t=%d peaks=%d troughs=%d）"
                         % (st_p, st_t, len(peaks), len(troughs)))
    peakNum = peaks[st_p]
    if len(x_data) - peakNum < PEAKS_MIN_COUNT:
        raise ValueError("data_cut: 切片起点越界（peakNum=%d，剩余 %d 点 < 最少 %d 点 PEAKS_MIN_COUNT）"
                         % (peakNum, len(x_data) - peakNum, PEAKS_MIN_COUNT))

    print("data_cut: 命中 i=%d j=%d H=%.4f 门限 %.4f~%.4f peakNum=%d 剩余 %d 点"
          % (hit_i, hit_j, H, lo, hi, peakNum, len(x_data) - peakNum))
    return x_data[peakNum:], y_data[peakNum:]


PACK_MIN_PAIR_AMP_RATIO = 0.30
PACK_PAIR_CHECK = 3


def packFirstTroughAfter(num_peak_3, num_trough_3, midPeak):
    """返回第一个下标大于 num_peak_3[midPeak] 的谷的序号，没有则 -1。"""
    for i in range(len(num_trough_3)):
        if num_trough_3[i] > num_peak_3[midPeak]:
            return i
    return -1


def packPairRatios(y_data, num_peak_3, num_trough_3, midPeak, midTrough, cutLen):
    """算「峰-谷配对幅度 / 切片牙深」的最小值，用来判断这个起点是不是真牙侧。

    t14 / t13 复核：data_cut 命中后 stIndex_p = i + upD - 1 会往后跳 2 个峰，
    在 10.31 那批数据上 p0[i+2] 常落在谷区，切片因此从谷底开始，
    切片内首个峰是谷区假峰 → 三对幅度只有 0.004~0.01（牙深 1.73~1.76），
    后面 Algrm_Luowen.checkFlankAmplitude 必然判不可测。
    这里在**切片自己的牙深**上量幅度比，与 checkFlankAmplitude 的口径一致。
    返回 None 表示该起点无法量（下标不足 / 牙深非正）。
    """
    if midTrough < 0:
        return None
    if midPeak + PACK_PAIR_CHECK - 1 >= len(num_peak_3):
        return None
    if midTrough + PACK_PAIR_CHECK - 1 >= len(num_trough_3):
        return None
    if midTrough + cutLen >= len(num_trough_3) or midPeak + cutLen >= len(num_peak_3):
        return None
    start = num_peak_3[midPeak]
    end = num_trough_3[midTrough + cutLen] + 1
    if end <= start or end > len(y_data):
        return None
    # 截断窗口必须真的能包住要用到的最后一颗峰，否则 data_luowenPack 后面
    # 那条「peak_new[-1] >= len(x_new)」的硬断言必然判 None。这里先筛掉，
    # 免得挑出一个注定要被拒的起点、反而把原本合法的 midPeak=0 挤掉。
    if num_peak_3[midPeak + cutLen] >= end:
        return None
    seg = y_data[start:end]
    if len(seg) < 2:
        return None
    span = float(max(seg) - min(seg))
    if span <= 0:
        return None
    ratios = []
    for k in range(PACK_PAIR_CHECK):
        amp = float(y_data[num_peak_3[midPeak + k]]) - float(y_data[num_trough_3[midTrough + k]])
        ratios.append(amp / span)
    return min(ratios), ratios, span


def pickPackStart(y_data, num_peak_3, num_trough_3, cutLen):
    """H1：选切片起始峰，返回 (midPeak, midTrough)。

    规则（先判默认再遍历，顺序不能反）：
      1) 原来固定的 midPeak=0 若三对幅度比都 >= PACK_MIN_PAIR_AMP_RATIO，
         **原样返回**——历史件与 10.31 的 #1/#4 都走这条，行为逐字节不变；
      2) 否则在所有起点里取「三对最小幅度比最大」的那个，让切片从真牙侧开始。
    两条都取不到（峰谷数不足等）时返回 (0, 原 midTrough)，交给调用方的
    下标自洽校验去判 None，保持既有降级链路。
    """
    first = packFirstTroughAfter(num_peak_3, num_trough_3, 0)
    r0 = packPairRatios(y_data, num_peak_3, num_trough_3, 0, first, cutLen)
    if r0 is not None and r0[0] >= PACK_MIN_PAIR_AMP_RATIO:
        return 0, first

    best = None
    for mp in range(len(num_peak_3)):
        mt = packFirstTroughAfter(num_peak_3, num_trough_3, mp)
        r = packPairRatios(y_data, num_peak_3, num_trough_3, mp, mt, cutLen)
        if r is None:
            continue
        if best is None or r[0] > best[0]:
            best = (r[0], mp, mt)
    if best is None:
        return 0, first if first >= 0 else 0
    if best[1] != 0:
        print("data_luowen: midPeak=0 三对幅度比不足（最小 %.4f < %.2f），"
              "改用 midPeak=%d（最小幅度比 %.4f）作为切片起点"
              % (r0[0] if r0 is not None else -1.0,
                 PACK_MIN_PAIR_AMP_RATIO, best[1], best[0]))
    return best[1], best[2]


def data_luowenPack(x_data, y_data, num_peak_3, num_trough_3, cutLen):
    """把**全局**峰/谷下标换算成截断切片内的**相对**下标，并校验自洽。

    t12 / 复核 finding F3b：原 data_luowen 直接
        x_new = x_data[num_peak_3[midPeak]:num_trough_3[midTrough + cutLen] + 1]
        peak_new.append(num_peak_3[midPeak + i] - num_peak_3[midPeak])
    后者按全局峰下标累加，前者只截到 num_trough_3[midTrough + cutLen]。
    当 distance 大到峰谷不再严格交错（如 LW_PEAKS_PITCH_MM=1.9 时 peaks=8/troughs=11），
    num_peak_3[midPeak + 2] 会跑到截断位置之后 → 返回的 peak_new 里出现
    >= len(x_new) 的下标 → Algrm_Luowen.LuoJiajiao 的 y_data[num_peak_3[2]] 越界。
    legacy 口径靠"峰谷严格交错"的隐式不变式恰好兜住，稳健分支一变口径就崩。

    这里把换算收拢成一处并显式校验：**任何越界/形态不自洽一律返回 None**，
    绝不把非法下标交给下游。返回 None 由调用方决定怎么降级。

    起点选择见 pickPackStart()（t14）：默认仍是 midPeak=0，
    只有 0 起点的三对幅度比不足时才换到真牙侧起点。
    """
    midPeak, midTrough = pickPackStart(y_data, num_peak_3, num_trough_3, cutLen)

    # 顶点数不足以支撑 cutLen 的累加（否则下面的 num_peak_3[midPeak + i] 直接 IndexError）
    if midPeak + cutLen >= len(num_peak_3):
        print("data_luowen: midPeak+cutLen=%d 超出峰数 %d，下标不自洽"
              % (midPeak + cutLen, len(num_peak_3)))
        return None
    if midTrough + cutLen >= len(num_trough_3):
        print("data_luowen: midTrough+cutLen=%d 超出谷数 %d，下标不自洽"
              % (midTrough + cutLen, len(num_trough_3)))
        return None

    endIndex = num_trough_3[midTrough + cutLen] + 1
    x_new = x_data[num_peak_3[midPeak]:endIndex]
    y_new = y_data[num_peak_3[midPeak]:endIndex]
    peak_new = [0]
    trough_new = [num_trough_3[midTrough] - num_peak_3[midPeak]]
    for i in range(1, cutLen + 1):
        peak_new.append(num_peak_3[midPeak + i] - num_peak_3[midPeak])
        trough_new.append(num_trough_3[midTrough + i] - num_peak_3[midPeak])

    # 硬断言：相对下标必须落在截断后的数组内（这是流到 Algrm_Luowen 的唯一契约）
    if len(x_new) < 1 or len(y_new) < 1:
        print("data_luowen: 截断后数组为空（start=%d end=%d），下标不自洽"
              % (num_peak_3[midPeak], endIndex))
        return None
    if peak_new[-1] >= len(x_new) or trough_new[-1] >= len(y_new):
        print("data_luowen: 下标越界 peak_new[-1]=%d trough_new[-1]=%d len(x_new)=%d len(y_new)=%d，"
              "拒绝返回给 Algrm_Luowen"
              % (peak_new[-1], trough_new[-1], len(x_new), len(y_new)))
        return None

    return x_new, y_new, peak_new, trough_new


def data_luowen(x_data, y_data, distance, cutLen, jianju):
    """峰谷下标 → 截断切片。稳健分支给出不自洽下标时自动退回 legacy 重算。

    唯一生产调用点是 luowenClass.cutData（main.py），返回值仍是
    (x_new, y_new, peak_new, trough_new) 四元组，调用契约不变。
    两条路都拿不到合法下标时抛 RuntimeError，由 run() 既有兜底记成
    "MEASURE FAILED (算法异常)"，而不是伪造 E,0;0,... 让现场误判为全 NG。
    """
    num_peak_3, num_trough_3 = data_findPeakTrough(x_data, y_data, distance)
    packed = data_luowenPack(x_data, y_data, num_peak_3, num_trough_3, cutLen)
    if packed is None:
        print("data_luowen: 稳健峰谷下标不自洽，退回 legacy 峰谷重算")
        num_peak_3, num_trough_3 = data_legacyPeakTrough(x_data, y_data, distance)
        packed = data_luowenPack(x_data, y_data, num_peak_3, num_trough_3, cutLen)
    if packed is None:
        raise RuntimeError("data_luowen: legacy 峰谷仍得不到合法下标（peaks=%d troughs=%d cutLen=%d）"
                           % (len(num_peak_3), len(num_trough_3), cutLen))
    return packed


def iBetween(alldex, index):
    for i in range(len(alldex) - 1):
        if index >= alldex[i] and index <= alldex[i + 1]:
            return i

    return 0


def dataSplit2(str):
    filter1 = str.split(",")
    for i in range(1, len(filter1)):
        filter1[i] = int(filter1[i])
    return str.split(",")


def dataSplit1(str):
    """兼容包装：切段逻辑已收敛到 ``luowen_param.split_param_segments``。

    保留本函数名是因为历史调用点（paraClass.updatePara）与现场脚本仍在用；
    实现只有一处，避免 main.py 与页面链路各写一份解析而口径漂移。
    """
    import luowen_param
    return luowen_param.split_param_segments(str)


class paraClass():
    def __init__(self):
        self.luoDingGao = None
        self.luoDiGao = None
        self.luoZhongGao = None
        self.luoGaoCha = None
        self.luoJianju = None
        self.luoJiaJiao1 = None
        self.luoJiaJiao2 = None
        self.luoJiaJiao3 = None
        self.jianju = None
        self.cutD = None
        self.numL = None
        self.ratio = None
        self.tanZhen = None
        self.LeiXin = None

    def updatePara(self, str1):
        str = str1
        # str = "N;4.000, 3, 5, 0.020;\
        # 71.000, 77.000, 7.001;\
        # 72.000, 75.000, 8.002;\
        # 3.000, 7.000, 9.003;\
        # 3.123, 7.022, 9.323;\
        # 4.000, 5.000, 9.006;\
        # 3.001, 3.002, 4.003;\
        # 5.000, 5.000, 6.000;\
        # 7.000, 8.000, 9.000"

        import luowen_param
        parsed = luowen_param.parse_param_text(str1)

        for key in luowen_param.ALGO_FIELDS:
            if key in parsed.algo:
                setattr(self, key, parsed.algo[key])

        ok, missing = luowen_param.apply_windows(self, parsed.windows)
        if missing:
            print("参数帧缺少公差窗口：%s" % luowen_param.missing_windows_text(missing))
        if parsed.clamped:
            print("参数帧上限/下限颠倒已归位：%s" % ",".join(parsed.clamped))
        if parsed.error:
            print("参数帧解析告警：%s" % parsed.error)

        return
        #


class luowenClass:
    def __init__(self, para):
        self.para = para
        # Jianju cutD numL ratio
        self.original_data = None
        self.original_PT = None
        self.new_data = None
        self.new_PT = None
        self.result = [0, 0, 0, 0, 0, 0, 0]
        self.transition = None
        self.cross = None
        # 夹角多点统计（P0-1）：默认 None = 开关关闭，下游依此判断"没有诊断数据"
        self.result_flank = None
        self.OKNG_Each = [0, 0, 0, 0, 0, 0, 0, 0]
        self.OKNG_All = 0
        self.hrls = None
        self.sendLuoDingGao = None
        self.sendLuoDiGao = None
        self.sendLuoZhongGao = None
        self.sendLuoGaoCha = None
        self.sendLuoJianju = None
        self.sendLuoJiaJiao1 = None
        self.sendLuoJiaJiao2 = None
        self.sendLuoJiaJiao3 = None
        self.tanZhen = para[5]
        self.xpeak = []
        self.xtrough = []
        self.LuoDingGao = []
        self.LuoDiGao = []
        self.LuoZhongGao = []
        self.LuoGaoCha = []
        self.LuoJianju = []
        self.LuoJiaJiao1 = []
        self.LuoJiaJiao2 = []
        self.LuoJiaJiao3 = []
        self.JiShu = 0

    def cutD(self):
        self.para[1]=self.para[1]+1

    def DZ_TEST(self):
        Size = 100
        X = np.linspace(1, Size, Size)
        data = np.random.randint(1, Size, Size)
        print(data)

        plt.plot(X, data, 'r')
        from scipy.signal import savgol_filter
        y = savgol_filter(data, 15, 2, mode='nearest')

        plt.plot(X, y, 'b', label='savgol')

        plt.show()

    def ShuJu_JiLu(self):
        self.LuoDingGao.append(self.result[0])
        self.LuoDiGao.append(self.result[1])
        self.LuoZhongGao.append(self.result[6])
        self.LuoGaoCha.append(self.result[2])
        self.LuoJianju.append(self.result[5])
        self.LuoJiaJiao1.append(self.result[3][0])
        self.LuoJiaJiao2.append(self.result[3][1])
        self.LuoJiaJiao3.append(self.result[4][1])
        self.JiShu = self.JiShu + 1
        if self.JiShu > 5:
            ZanCun = []
            ZanCun.append(sorted(self.LuoDingGao))
            self.LuoDingGao=ZanCun
            ZanCun=self.LuoDingGao[1:-1]
            self.result[0]=sum(ZanCun)/len(ZanCun)

    def DZ_2255(self):
        # 处理数据，找到所有最大值和最小值区间
        y_data = self.original_data[1]
        x_data = self.original_data[0]

        start_num = round(len(y_data) * 0.6)
        end_num = round(len(y_data) * 0.7)
        X_TOP = []
        Y_TOP = []

        # 获取基准大径最高点的值
        for i in range(0, end_num):
            Y_TOP.append(y_data[i])
            X_TOP.append(x_data[i])
        Ymax = max(Y_TOP)
        X_TOP = []
        Y_TOP = []
        for i in range(0, len(y_data)):
            if abs(y_data[i] - Ymax) < 0.05:
                Y_TOP.append(y_data[i])
                X_TOP.append(round(x_data[i] * 100))
        num1 = 0
        num2 = 0
        for i in range(1, len(Y_TOP)):
            num1 = num1 + Y_TOP[i]
            num2 = num2 + 1
        YTOP_Num = abs(num1 / num2)

        # 获取正常波峰波谷最大最小值
        X_TOP = []
        Y_TOP = []
        for i in range(start_num, end_num):
            Y_TOP.append(y_data[i])
            X_TOP.append(x_data[i])
        max_value = max(Y_TOP)
        min_value = min(Y_TOP)

        y_data = self.original_data[1]
        x_data = self.original_data[0]
        X_TOP = []
        Y_TOP = []

        # 最低点 最小值过滤
        ylist = []
        for i in range(0, len(y_data)):
            if abs(y_data[i] - min_value) < 0.2:
                ylist.append(y_data[i])

        num1 = 0
        num2 = 0
        y_data_Min = []
        X_data_Min = []
        for i in range(0, len(ylist)):
            num1 = num1 + ylist[i]

        num2 = num1 / len(ylist)
        for i in range(0, len(y_data)):
            if abs(y_data[i] - num2) < 0.1:
                y_data_Min.append(y_data[i])
                X_data_Min.append(round(x_data[i] * 100))

        # 最高点 最大值过滤
        ylist = []
        for i in range(0, len(y_data)):
            if abs(y_data[i] - max_value) < 0.1:
                ylist.append(y_data[i])

        num1 = 0
        num2 = 0
        for i in range(0, len(ylist)):
            num1 = num1 + ylist[i]
        num2 = num1 / len(ylist)

        y_data_Max = []
        X_data_Max = []
        for i in range(len(y_data)):
            if abs(y_data[i] - num2) < 0.1:
                y_data_Max.append(y_data[i])
                X_data_Max.append(x_data[i] * 100)

        # 区间划分低
        Jilu_XMinNum = []
        for i in range(0, len(X_data_Min)):
            if i == 0 or i == len(X_data_Min) - 1:
                Jilu_XMinNum.append(X_data_Min[i])
            else:
                if abs(X_data_Min[i] - X_data_Min[i - 1]) > 100:
                    Jilu_XMinNum.append(X_data_Min[i - 1])
                    Jilu_XMinNum.append(X_data_Min[i])
        # 区间划分高
        Jilu_XMaxNum = []
        for i in range(0, len(X_data_Max)):
            if i == 0 or i == len(X_data_Max) - 1:
                Jilu_XMaxNum.append(X_data_Max[i])
            else:
                if abs(X_data_Max[i] - X_data_Max[i - 1]) > 100:
                    # if X_data_Max[i] > Jilu_XMinNum[0]:
                    Jilu_XMaxNum.append(X_data_Max[i - 1])
                    Jilu_XMaxNum.append(X_data_Max[i])
        # plt.cla()
        # plt.plot(X_TOP, Y_TOP, label='Peak', color='black', markersize=10)
        # plt.plot(X_data_Max, y_data_Max, label='Peak', color='red', markersize=10)
        # plt.plot(X_data_Min, y_data_Min, label='Peak', color='blue', markersize=10)
        # plt.show()

        self.xpeak = Jilu_XMaxNum
        self.xtrough = Jilu_XMinNum

        # 获取读取区间
        DuQu_Start = self.para[1]
        # 计算区间波峰最大值
        XMAX_Start = Jilu_XMaxNum[(DuQu_Start) * 2]
        XMAX_End = Jilu_XMaxNum[(DuQu_Start) * 2 + 1]
        # Jianju = abs(XMAX_Start - Jilu_XMaxNum[DuQu_Start * 2])
        Jianju = abs(XMAX_Start - XMAX_End)
        ChaZhi = XMAX_End - XMAX_Start
        XMAX_Start = round(XMAX_Start + ChaZhi * 0.2)
        XMAX_End = round(XMAX_End - ChaZhi * 0.2)
        y_data = self.original_data[1]
        num1 = 0
        num2 = 0
        numlist1 = []
        for i in range(XMAX_Start, XMAX_End):
            num1 = num1 + y_data[i]
            numlist1.append(y_data[i])
            num2 = num2 + 1
        num3 = num1 / num2
        LuoDingGao = YTOP_Num - num3

        # 计算区间波峰最小值
        XMin_Start = Jilu_XMinNum[(DuQu_Start) * 2]
        XMin_End = Jilu_XMinNum[(DuQu_Start) * 2 + 1]
        ChaZhi = XMin_End - XMin_Start
        XMin_Start = round(XMin_Start + ChaZhi * 0.2)
        XMin_End = round(XMin_End - ChaZhi * 0.2)
        num4 = 0
        num5 = 0
        numlist2 = []
        for i in range(XMin_Start, XMin_End):
            num4 = num4 + y_data[i]
            numlist2.append(y_data[i])
            num5 = num5 + 1
        num6 = num4 / num5
        LuoDiGao = YTOP_Num - num6
        LuoGaoCha = abs(LuoDingGao - LuoDiGao)
        LuoZhongGao = (LuoDingGao + LuoDiGao) / 2

        self.result[0] = LuoDingGao
        self.result[1] = LuoDiGao
        self.result[2] = LuoGaoCha
        self.result[3] = [0, 0, 0]
        self.result[4] = [0, 0, 0]
        self.result[5] = Jianju / 100
        self.result[6] = LuoZhongGao
        print("解析完成")

    def getData(self):
        x_data, y_data = data_get()
        # from scipy.signal import savgol_filter
        # y_data = savgol_filter(y_data, 31, 1, mode='nearest')
        self.original_data = [x_data, y_data]


    def findPeakTrough(self):
        self._periodic_extrema_for_cut = None
        # C 方案：先裁掉扫描起点到「激光真正落到螺纹上」之间的引入段。
        # 这一段没有真实牙顶，却会按数组位置排在峰表最前面，把下游按位置取峰的
        # 逻辑（fnum、stIndex_p 门限起点）整体带偏；判据与实测见 leadInTrimIndex()。
        # 设为 LW_LEGACY_FNUM=1 时不裁，行为与改造前一致（可回退）。
        if not envBool(LW_LEGACY_FNUM, False):
            # 周期识别需要完整引入段；先裁剪会缩短它，使已确认的牙列误退 legacy。
            periodic = None
            if not peaksConfig()["enable"]:
                periodic = _periodic_thread_extrema(
                    self.original_data[0], self.original_data[1], self.para[0])
            trim_index = self.trimLeadIn()
            if periodic is not None:
                # original_PT 始终相对于 original_data，原始轮廓仍由 plot_original_data 保留。
                peaks, troughs = periodic
                peaks = peaks[peaks >= trim_index] - trim_index
                troughs = troughs[troughs >= trim_index] - trim_index
                if len(peaks) >= 6 and len(troughs) >= 6:
                    self.original_PT = [peaks, troughs]
                    self._periodic_extrema_for_cut = (peaks.copy(), troughs.copy())
                    return
        # t8 / 复核 finding F1：把下游真实需要的峰谷数下限传下去（numL = para[2]）。
        # Algrm_Luowen.LuoJiajiao 要 [0..2] 三对、cutData 要 num_trough_3[midTrough+cutLen]、
        # getLuoShuiping 要 original_PT[0][stIndex_p:-1] 非空。取不到就退回 PEAKS_MIN_COUNT，
        # 绝不让异常改变既有调用行为（稳健分支关掉时 options 根本不被下游使用）。
        opt = None
        try:
            opt = {"min_count": 2 + int(self.para[2]) + 2}
        except (IndexError, TypeError, ValueError):
            opt = {"min_count": PEAKS_MIN_COUNT}
        num_peak_3, num_trough_3 = data_findPeakTrough(self.original_data[0], self.original_data[1], self.para[0], opt)
        self.original_PT = [num_peak_3, num_trough_3]

    def trimLeadIn(self):
        """把扫描起点的引入段从 original_data 里剔掉（就地替换，不改调用契约）。

        为什么改在这里、而不是 getLuoShuiping 里：引入段污染的是「峰谷列表本身」
        （伪峰占了前几号位置）和「峰谷基线拟合的输入」，下游每个按位置取峰的步骤
        都受影响；只修一处会留下同一份数据两套口径。
        裁剪后 x 仍然是从扫描起点算起的绝对位置（差值不变），
        hrLine1 用的 startMM=3 与各 x 读数的含义都不变。
        """
        x_data, y_data = self.original_data
        if getattr(self, "plot_original_data", None) is None:
            self.plot_original_data = self.original_data
        k = leadInTrimIndex(y_data)
        if k <= 0:
            return 0
        self.original_data = [x_data[k:], y_data[k:]]
        print("findPeakTrough: 剔除引入段 %d 点（x<%.3fmm，激光未落到螺纹上）"
              % (k, x_data[k] if k < len(x_data) else x_data[-1]))
        return k


    def cutData(self):
        x_now, y_now = data_cut(self.original_data[0], self.original_data[1], self.para[1], self)
        periodic = getattr(self, "_periodic_extrema_for_cut", None)
        if periodic is None and not peaksConfig().get("enable"):
            periodic = _periodic_thread_extrema(self.original_data[0], self.original_data[1], self.para[0])
        if periodic is not None:
            # 长引入段已识别出的真牙表直接平移到切片；重新 find_peaks 会丢失
            # 切片首端那个真峰（scipy 不把端点当极值），并重新引入固定点距误杀。
            offset = len(self.original_data[0]) - len(x_now)
            ps = [int(i) - offset for i in periodic[0] if i >= offset]
            ts = [int(i) - offset for i in periodic[1] if i >= offset]
            packed = data_luowenPack(x_now, y_now, ps, ts, self.para[2])
            if packed is None:
                raise ValueError("data_luowen: 周期牙列切片不足，拒绝退回含伪峰的 legacy 表")
            x_new, y_new, peak_new, trough_new = packed
        else:
            x_new, y_new, peak_new, trough_new = data_luowen(x_now, y_now, self.para[0], self.para[2], self.para[0])
        self.new_data = [x_new, y_new]
        self.new_PT = [peak_new, trough_new]


    def getLuoGao(self):
        result_LuoGaoCha \
            = Algrm_Luowen.LuoGao(self.new_data[1], self.new_PT[0], self.new_PT[1])

        self.result[2] = result_LuoGaoCha


    def getLuoJiajiao(self):
        result_J1, result_J2, result_Jianju = \
            Algrm_Luowen.LuoJiajiao \
                (self.new_data[0], self.new_data[1], self.new_PT[0], self.new_PT[1],
                 self.result[2], self.para[3], self)

        self.result[3] = result_J1
        self.result[4] = result_J2
        self.result[5] = result_Jianju

        # ---- 夹角多点统计（P0-1）：只做诊断，不参与 OK/NG、不进 PLC 报文 ----
        # 关闭（默认）时 result_flank 保持 None 且不打印任何行 → 与改造前逐字段相同。
        if envBool(JIAJIAO_ENV_MULTI, False):
            st = flankAngleStats(self.transition)
            self.result_flank = st if st.get("n", 0) > 0 else None
            if self.result_flank is not None:
                print("jiajiao_multi: n=%d mean=%.4f min=%.4f max=%.4f range=%.4f std=%.4f"
                      % (st["n"], st["mean"], st["min"], st["max"], st["range"], st["std"]))
                print("jiajiao_multi: angles=%s" % (st.get("angles"),))
            else:
                print("jiajiao_multi: no data (transition=%s)" % (self.transition,))
        else:
            self.result_flank = None


    def firstPlot(self, connect):
        myPlot.firstPlot(self, connect1=connect)


    def getLuoShuiping(self):
        # F7 修复（t13）：原实现在「阈值带 0.85~1.15 倍径差」一次都没命中时，
        # stIndex_p / stIndex_t 从未被赋值，下一行切片直接
        # UnboundLocalError: cannot access local variable 'stIndex_p'。
        # 10.31 现场 8/10 份正是这样死在水平基准线这一步（与 Algrm_Luowen.py 里
        # j*_1/j*_2 靠「一定能命中」的隐式不变式是同一类病灶）。
        # 这里给出确定行为：未命中 -> 退回「从第 1 个峰/谷开始」的保守语义
        # （第 0 个是切片边界点 peak_new[0]=0，不是真波峰，本来就不该进拟合），
        # 并打印一行告警说明门限值，绝不静默。若连这一保守语义都凑不出 2 个点，
        # 才抛带上下文的 ValueError，由 run() 兜底记 MEASURE FAILED。
        stIndex_p = None
        stIndex_t = None
        if len(self.original_PT[0]) < 2 or len(self.original_PT[1]) < 2:
            raise ValueError(
                "getLuoShuiping: 峰谷点不足（peaks=%d troughs=%d），水平基准线不可定"
                % (len(self.original_PT[0]), len(self.original_PT[1])))
        for i in range(len(self.original_PT[0])):
            j = iBetween(self.original_PT[1], self.original_PT[0][i])
            if j + 1 >= len(self.original_PT[1]):
                continue
            ptk_1 = self.original_data[1][self.original_PT[0][i]]
            tk_1 = self.original_data[1][self.original_PT[1][j]]
            tk_2 = self.original_data[1][self.original_PT[1][j + 1]]
            # print (ptk_1,tk_1,tk_2)
            if (ptk_1 - tk_1) > self.result[2] * 0.85 and (ptk_1 - tk_1) < self.result[2] * 1.15 and (ptk_1 - tk_2) > \
                    self.result[2] * 0.85 and (ptk_1 - tk_2) < self.result[2] * 1.15:
                stIndex_p = i + 1
                stIndex_t = j + 1
                break

        if stIndex_p is None or (len(self.original_PT[0]) - stIndex_p) < 2 \
                or (len(self.original_PT[1]) - stIndex_t) < 2:
            hit_p = stIndex_p
            hit_t = stIndex_t
            stIndex_p = 1
            stIndex_t = 1
            print("getLuoShuiping: 径差门限 %.6f~%.6f 在 %d 个峰上无可用命中"
                  "（result[2]=%.6f，命中 stIndex_p=%s stIndex_t=%s 切片不足 2 点），"
                  "改用全段峰谷拟合基准线（stIndex_p=1, stIndex_t=1）"
                  % (self.result[2] * 0.85, self.result[2] * 1.15,
                     len(self.original_PT[0]), self.result[2],
                     str(hit_p), str(hit_t)))

        peakList = self.original_PT[0][stIndex_p:-1]
        troughList = self.original_PT[1][stIndex_t:-1]
        if len(peakList) < 2 or len(troughList) < 2:
            raise ValueError(
                "getLuoShuiping: 切片后峰谷不足（peaks=%d troughs=%d，stIndex_p=%d stIndex_t=%d），"
                "水平基准线不可定"
                % (len(peakList), len(troughList), stIndex_p, stIndex_t))
        xPeakData = []
        yPeakData = []
        xToughData = []
        yToughData = []

        for i in range(len(peakList)):
            xPeakData.append(self.original_data[0][peakList[i]])
            yPeakData.append(self.original_data[1][peakList[i]])
        for i in range(len(troughList)):
            xToughData.append(self.original_data[0][troughList[i]])
            yToughData.append(self.original_data[1][troughList[i]])

        # 基准线拟合：默认关 = 原样 np.polyfit（逐字节等价）；LW_HUBER_ENABLE=1 走 Huber
        ll1 = fitLineHuber(xPeakData, yPeakData, "PEAK")
        ll2 = fitLineHuber(xToughData, yToughData, "TROUGH")

        startMM = 3
        #
        hrLine1 = [[startMM, ll1[0] * startMM + ll1[1]], [xPeakData[-1], yPeakData[-1]]]
        hrLine2 = [[startMM, ll2[0] * startMM + ll2[1]], [xToughData[-1], yToughData[-1]]]
        # hrlLine3 = [[startMM, self.original_data[1][0]], [startMM, self.original_data[1][0]]]
        # 基准大径激光读数值
        # C 方案：取「全部牙顶峰值读数的中位数」，而不是数组里最靠前的 3 个峰。
        # 为什么必须改：原来的 XDaJinData 取的是峰表的第 0/1/2 号元素，而峰表最前面
        # 可能全是引入段的伪峰；这几个位置是伪峰还是真牙顶，取决于起点几微米的抖动。
        # 实测（11.3 同一产品 7 份）：只把第 6 份的第 2 个采样点抬高 10μm，首峰下标
        # 从 63 变 1，fnum 差 0.52mm，上报大径 97.61 -> 98.64（跳变 1.04mm）。
        # 中位数对个别伪峰/漏检天然不敏感，且不依赖任何绝对毫米阈值。
        # LW_LEGACY_FNUM=1 时回到改造前的「前 3 峰均值」，并连同一处顺带的副作用一起
        # 原样保留（旧代码在拟合之后又往 yPeakData 追加了 3 个值，使 hrLine1/hrLine2 的
        # 第二个端点实际取到第 3 个峰而不是最后一个峰）。该端点只被 myPlot 用来画线，
        # 不参与任何结果计算，保留它是为了让回退路径与改造前逐字等价。
        if envBool(LW_LEGACY_FNUM, False):
            fnum = 0.0
            XDaJinData = [self.original_PT[0][0], self.original_PT[0][1], self.original_PT[0][2]]
            for i in range(len(XDaJinData)):
                yPeakData.append(self.original_data[1][peakList[i]])
                fnum = fnum + self.original_data[1][XDaJinData[i]]
            fnum = fnum / 3
        else:
            peak_vals = [self.original_data[1][idx] for idx in self.original_PT[0]]
            fnum = float(np.median(peak_vals)) if peak_vals else 0.0
        hrlLine3 = [[startMM, fnum], [startMM, fnum]]
        hrLine4 = [[startMM, (hrLine1[0][1] + hrLine2[0][1]) / 2],
                   [(hrLine1[1][0] + hrLine2[1][0]) / 2, (hrLine1[1][1] + hrLine2[1][1]) / 2]]

        # print ("hrLine4",hrLine4)
        for i in range(len(self.original_data[0])):
            if self.original_data[0][i] > startMM:
                hrlLine3[0][1] = self.original_data[1][i]
                hrlLine3[1][1] = self.original_data[1][i]
                break

        # self.hrls.append(hrlLine3)

        self.hrls = [hrLine1, hrLine2, hrlLine3, hrLine4]

        result_LuoDingGao = fnum - hrLine1[0][1]
        result_LuoDiGao = fnum - hrLine2[0][1]
        # result_LuoDiGao = Ymax
        result_LuoGaoCha = abs(result_LuoDingGao - result_LuoDiGao)
        result_LuoZhongGao = (abs(result_LuoDingGao) + abs(result_LuoDiGao)) / 2.0
        self.result[0] = result_LuoDingGao
        self.result[1] = result_LuoDiGao
        self.result[2] = result_LuoGaoCha
        self.result[6] = result_LuoZhongGao
        # print ("hrls",self.hrls)


    def getBuchang(self, para1):
        print("")
        print("Orignial result_LuoDingGao", self.result[0])
        print("Orignial result_LuoDiGao", self.result[1])
        print("Orignial result_LuoZhongGao", self.result[6])
        print("Orignial result_LuoGaoCha", self.result[2])
        print("Orignial result_Jianju", self.result[5])
        print("Orignial result_J1", self.result[3])
        print("Orignial result_J2", self.result[4])
        # print(self.result[0], self.original_data[1][0])
        # print(self.result[1], self.original_data[1][0])
        # stardD = self.hrls[2][0][1]
        stardD = 0
        self.sendLuoDingGao = round((self.result[0] * 2 + para1.luoDingGao[2] + stardD) + self.tanZhen, 4)
        # self.sendLuoDingGao = round((self.result[0] * 2 + para1.luoDingGao[2] + stardD), 4)
        print("a1", -self.result[0])
        print("a2", para1.luoDingGao[2])
        print("a3", self.tanZhen)
        print("a4", stardD)

        self.sendLuoDiGao = round((self.result[1] * 2 + para1.luoDiGao[2] + stardD) + self.tanZhen, 4)
        self.sendLuoZhongGao = round((self.result[6] * 2 + para1.luoZhongGao[2] + stardD) + self.tanZhen, 4)
        # self.sendLuoDiGao = round((self.result[1] * 2 + para1.luoDiGao[2] + stardD), 4)
        # self.sendLuoZhongGao = round((self.result[6] * 2 + para1.luoZhongGao[2] + stardD), 4)
        self.sendLuoGaoCha = round(self.result[2] + para1.luoGaoCha[2], 4)
        self.sendLuoJianju = round(self.result[5] + para1.luoJianju[2], 4)
        self.sendLuoJiaJiao1 = round(self.result[3][0] + para1.luoJiajiao1[2], 3)
        self.sendLuoJiaJiao2 = round(self.result[3][1] + para1.luoJiajiao2[2], 3)
        self.sendLuoJiaJiao3 = round(self.result[4][1] + para1.luoJiajiao3[2], 3)

        print("Final result_LuoDingGao", self.sendLuoDingGao)
        print("Final result_LuoDiGao", self.sendLuoDiGao)
        print("Final result_LuoZhongGao", self.sendLuoZhongGao)
        print("Final result_LuoGaoCha", self.sendLuoGaoCha)
        print("Final result_Jianju", self.sendLuoJianju)
        print("Final result_J1", self.sendLuoJiaJiao1)
        print("Final result_J2", self.sendLuoJiaJiao2)
        print("Final result_J3", self.sendLuoJiaJiao3)

        return


    def getBuchang_2055(self, para1):
        print("")
        print("Orignial result_LuoDingGao", self.result[0])
        print("Orignial result_LuoDiGao", self.result[1])
        print("Orignial result_LuoZhongGao", self.result[6])
        print("Orignial result_LuoGaoCha", self.result[2])
        print("Orignial result_Jianju", self.result[5])
        print("Orignial result_J1", self.result[3])
        print("Orignial result_J2", self.result[4])
        # self.sendLuoDingGao = round((self.result[0] * 2 + para1.luoDingGao[2]) + self.tanZhen, 4)
        self.sendLuoDingGao = round((self.result[0] * 2 + para1.luoDingGao[2]), 4)

        # self.sendLuoDiGao = round((self.result[1] * 2 + para1.luoDiGao[2]) + self.tanZhen, 4)
        # self.sendLuoZhongGao = round((self.result[6] * 2 + para1.luoZhongGao[2]) + self.tanZhen, 4)
        self.sendLuoDiGao = round((self.result[1] * 2 + para1.luoDiGao[2]), 4)
        self.sendLuoZhongGao = round((self.result[6] * 2 + para1.luoZhongGao[2]), 4)

        self.sendLuoGaoCha = abs(round((self.sendLuoDiGao - self.sendLuoDingGao), 4))
        self.sendLuoJianju = round(self.result[5] + para1.luoJianju[2], 4)
        self.sendLuoJiaJiao1 = round(self.result[3][0] + para1.luoJiajiao1[2], 3)
        self.sendLuoJiaJiao2 = round(self.result[3][1] + para1.luoJiajiao2[2], 3)
        self.sendLuoJiaJiao3 = round(self.result[4][1] + para1.luoJiajiao3[2], 3)

        print("Final result_LuoDingGao", self.sendLuoDingGao)
        print("Final result_LuoDiGao", self.sendLuoDiGao)
        print("Final result_LuoZhongGao", self.sendLuoZhongGao)
        print("Final result_LuoGaoCha", self.sendLuoGaoCha)
        print("Final result_Jianju", self.sendLuoJianju)
        print("Final result_J1", self.sendLuoJiaJiao1)
        print("Final result_J2", self.sendLuoJiaJiao2)
        print("Final result_J3", self.sendLuoJiaJiao3)

        return


    def updataFinalResult(self, para1):
        if para1.luoDiGao[0] >= self.sendLuoDiGao >= para1.luoDiGao[1]:
            self.OKNG_Each[0] = 1
        else:
            print("LuoDaJing NG")
            self.OKNG_Each[0] = 0

        if para1.luoZhongGao[0] >= self.sendLuoZhongGao >= para1.luoZhongGao[1]:
            self.OKNG_Each[1] = 1
        else:
            print("LuoZhongJing NG")
            self.OKNG_Each[1] = 0

        print(para1.luoDingGao[0])
        print(para1.luoDingGao[1])
        if para1.luoDingGao[0] >= self.sendLuoDingGao >= para1.luoDingGao[1]:
            self.OKNG_Each[2] = 1
        else:
            print("LuoXiaoJing NG")
            self.OKNG_Each[2] = 0

        if para1.luoGaoCha[0] >= self.sendLuoGaoCha >= para1.luoGaoCha[1]:
            self.OKNG_Each[3] = 1
        else:
            print("LuoGaoCha NG")
            self.OKNG_Each[3] = 0

        if para1.luoJianju[0] >= self.sendLuoJianju >= para1.luoJianju[1]:
            self.OKNG_Each[4] = 1
        else:
            print("LuoJianju NG")
            self.OKNG_Each[4] = 0

        if self.para[4] == 2:
            self.OKNG_Each[5] = 1
            self.OKNG_Each[6] = 1
            self.OKNG_Each[7] = 1
            self.sendLuoJiaJiao1 = 0
            self.sendLuoJiaJiao2 = 0
            self.sendLuoJiaJiao3 = 0
        else:
            if para1.luoJiajiao1[0] >= self.sendLuoJiaJiao1 >= para1.luoJiajiao1[1]:
                self.OKNG_Each[5] = 1
            else:
                print("LuoJiajiao1 NG")
                self.OKNG_Each[5] = 0

            if para1.luoJiajiao2[0] >= self.sendLuoJiaJiao2 >= para1.luoJiajiao2[1]:
                self.OKNG_Each[6] = 1
            else:
                print("LuoJiajiao2 NG")
                self.OKNG_Each[6] = 0

            if para1.luoJiajiao3[0] >= self.sendLuoJiaJiao3 >= para1.luoJiajiao3[1]:
                self.OKNG_Each[7] = 1
            else:
                print("LuoJiajiao3 NG")
                self.OKNG_Each[7] = 0

        self.OKNG_All = 1
        for i in range(0, 8):
            if self.OKNG_Each[i] == 0:
                self.OKNG_All = 0

        if self.OKNG_All == 1:
            print("OK!!!")
        else:
            print("NG!!!")


    def plotAll(self, connect1):
        myPlot.data_plotAll(self, connect1)


    def sanweiConvert(str):
        b = str(str, encoding="utf-8")
        f1 = b.find("##")
        f2 = b.find('!!')
        c = b[f1 + 2:f2]
        d = c.split(";")

        print("recv convert: ", d)
        return d


def sendSanwei(str):
    b_1 = "##".encode('ascii')
    b_3 = str.encode('ascii')
    b_2 = len(b_3) + 5
    b_2 = struct.pack('i', b_2)
    b_4 = sumByte(b_2 + b_3)
    b_5 = "!!".encode('ascii')
    # print ("len",len(b_1),len(b_2),len(b_3),len(b_4),len(b_5))
    sendBytes = b_1 + b_2 + b_3 + b_4 + b_5
    # print("", sendBytes)

    return sendBytes


def sumByte(buffer):
    sumInt = 0
    for i in range(len(buffer)):
        sumInt += buffer[i]

    yushu = ((sumInt + 52) % 127)
    sum_Byte = struct.pack('b', yushu)
    return sum_Byte


def data_recv_udp(s):
    data = s.recv(1024)  # 一次接收1024字节
    print("三维接收:", data)
    return data


def run(r, id, sockets, connect1=True):
        try:
            para1 = paraClass()

            if connect1:

                # s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                # s.bind(("192.168.8.104", 19967))  # 绑定服务器的ip和端口
                # s.bind(("192.168.8.239", 19967))  # 绑定服务器的ip和端口
                sockets.sendto(sendSanwei("K,1;" + id), ("192.168.10.232", 7125))
                # sendBytes = sendSanwei(sendStr)
                # ok,use_str= sanweiToMyStr(sendBytes)

                data = data_recv_udp(sockets)
                ues_ok, use_str = sanweiToMyStr(data)
                if ues_ok == False:
                    print("ERROR: sanweiToMyStr", use_str)
                    return

                para1.updatePara(use_str)
                print(para1.jianju)
                print(para1.cutD)
                print(para1.numL)
                print(para1.LeiXin)
                print(para1.ratio)
                print(para1.luoDiGao)
                print(para1.luoZhongGao)
                print(para1.luoDingGao)
                print(para1.luoGaoCha)
                print(para1.luoJianju)
                print(para1.luoJiajiao1)
                print(para1.luoJiajiao2)
                print(para1.luoJiajiao3)

            else:
                para1.luoDiGao = [300, -300, 0]
                para1.luoZhongGao = [300, -300, 0]
                para1.luoDingGao = [300, -300, 0]
                para1.luoGaoCha = [10, 0, 0]
                para1.luoJianju = [10, 0, 0]
                para1.luoJiajiao1 = [0, 0, 0]
                para1.luoJiajiao2 = [0, 0, 0]
                para1.luoJiajiao3 = [0, 0, 0]

                para1.jianju = 1.6  # 2.7  #1.4
                para1.cutD = 3
                para1.numL = 2
                para1.ratio = 0.19
                para1.LeiXin = 1

            para1.tanZhen = r
            lw1 = luowenClass([para1.jianju, para1.cutD, para1.numL, para1.ratio, para1.LeiXin, para1.tanZhen])
            lw1.getData()
            # lw1.firstPlot(connect1)
            if para1.LeiXin == 1:
                lw1.findPeakTrough()
                lw1.cutData()
                lw1.getLuoGao()
                lw1.getLuoJiajiao()
                lw1.getLuoShuiping()
                lw1.getBuchang(para1)
            else:
                lw1.DZ_2255()
                lw1.getBuchang_2055(para1)


            lw1.updataFinalResult(para1)
            lw1.plotAll(connect1)

            send_str_sanwei = "K,2;" + str("%.4f" % lw1.sendLuoDiGao) + "," + str("%.4f" % lw1.sendLuoZhongGao) + "," + str(
                "%.4f" % lw1.sendLuoDingGao) + "," + \
                              str("%.4f" % lw1.sendLuoGaoCha) + "," + str("%.4f" % lw1.sendLuoJianju) + "," + str(
                "%.4f" % lw1.sendLuoJiaJiao1) + "," + str("%.4f" % lw1.sendLuoJiaJiao2) + "," + str(
                "%.4f" % lw1.sendLuoJiaJiao3)
            from openpyxl import load_workbook

            # 1. 加载现有Excel文件
            file_path = 'D:\\lW_JianCe\\data_luowen\\检测数据.xlsx'  # 替换为你的Excel文件路径
            wb = load_workbook(file_path)
            ws = wb.active  # 获取活动工作表（也可通过名称选择：wb['SheetName']）

            # 2. 读取现有数据（示例：打印前5行）
            print("现有数据预览：")
            for row in ws.iter_rows(min_row=1, max_row=min(5, ws.max_row), values_only=True):
                print(row)

            # 3. 确定最后一行位置
            next_row = ws.max_row + 1

            # 4. 准备新数据（列表格式）
            timestamp = datetime.now()
            formatted_time = timestamp.strftime("%Y-%m-%d %H:%M:%S")
            # S2：cross 列由 buildCrossCols 兜底，LeiXin=2 时留空而非崩溃
            cross_cols = buildCrossCols(lw1)

            new_data = [formatted_time, lw1.tanZhen, lw1.sendLuoDiGao, lw1.sendLuoZhongGao, lw1.sendLuoDingGao,
                        lw1.sendLuoGaoCha, lw1.sendLuoJianju, lw1.sendLuoJiaJiao1, lw1.sendLuoJiaJiao2,
                        lw1.sendLuoJiaJiao3] + cross_cols

            # 5. 将新数据写入最后一行之后
            for col_index, value in enumerate(new_data, start=1):
                ws.cell(row=next_row, column=col_index, value=value)

            # 6. 保存文件（重要！）
            wb.save(file_path)
            print(f"\n成功在{next_row}行添加新数据: {new_data}")

            # s_str= "E,1;1,1,1,1,1,1,1,1;111111,2222222,3333333,4444444,5555555,666666,777777,8888888"
            send_str_plc = "E," + str(int(lw1.OKNG_All)) + ";" + str(int(lw1.OKNG_Each[0])) + "," + str(
                int(lw1.OKNG_Each[1])) + "," + str(
                int(lw1.OKNG_Each[2])) + "," + str(int(lw1.OKNG_Each[3])) + "," + str(int(lw1.OKNG_Each[4])) + "," + str(
                int(lw1.OKNG_Each[5])) + "," + str(int(lw1.OKNG_Each[6])) + "," + str(int(lw1.OKNG_Each[7])) + ";" \
                           + str(int(lw1.sendLuoDiGao * 1000)) + "," + str(int(lw1.sendLuoZhongGao * 1000)) + "," + str(
                int(lw1.sendLuoDingGao * 1000)) + "," + str(int(lw1.sendLuoGaoCha * 1000)) + "," + str(
                int(lw1.sendLuoJianju * 1000)) + "," + str(
                int(lw1.sendLuoJiaJiao1 * 1000)) + "," + str(int(lw1.sendLuoJiaJiao2 * 1000)) + "," + str(
                int(lw1.sendLuoJiaJiao3 * 1000))

            if connect1:
                sockets.sendto(sendSanwei(send_str_sanwei), ("192.168.10.232", 7125))

            return lw1, send_str_plc

        except Exception as e:
            print('SUB ERROR IS :', e.__class__.__name__, e)
            writeErrorLog(e, "SUB ERROR")
            # t8 / 复核 finding F1：把「算法崩了」与「真的 NG」在日志里分开。
            # 两种情况的 PLC 报文都必须是 E,0;0,...（B1 要求测不出就判 NG，报文契约不变），
            # 但现场过去只看到"莫名全 NG"，无法判断是件真不合格还是算法炸了。
            # 这里只加 print，不碰报文、不碰 OKNG_All。
            # 一律用 locals().get 取值：异常可能发生在 lw1 构造之前（比如 getData），
            # 直接引用名字会抛 NameError 把真正的异常盖掉。
            try:
                _lw = locals().get("lw1")
                _pc = -1
                _tc = -1
                if _lw is not None and getattr(_lw, "original_PT", None):
                    _pc = len(_lw.original_PT[0])
                    _tc = len(_lw.original_PT[1])
                _pc_cfg = peaksConfig()
                print("MEASURE FAILED (算法异常，不是真的 NG): peaks=%d troughs=%d robust_switch=%s prom_mm=%.4f prom_frac=%.4f"
                      % (_pc, _tc, "on" if _pc_cfg.get("enable") else "off",
                         float(_pc_cfg.get("prom_mm") or 0.0), float(_pc_cfg.get("prom_frac") or 0.0)))
            except Exception as e2:
                print("MEASURE FAILED (算法异常，不是真的 NG): 诊断信息不可用:", e2.__class__.__name__, e2)
            # B1：测量失败必须判 NG（OKNG_All 位 = 0），
            # 绝不能用 "E,1;..." 让 PLC 把一次失败当成合格品放行。
            return None, "E,0;0,0,0,0,0,0,0,0;0,0,0,0,0,0,0,0"


def cli_replay(argv):
    """离线复现一件：只跑算法，不联网、不绑端口、不写 Excel、不画图。

    用途：现场怀疑「这一件是不是算错了」时，把当时的 CSV 拿来重算一遍，
          看上报值和真实牙型角，而不必让 PLC 再触发一次。

    用法：
        python main.py --replay "D:\\path\\Example (10).csv"
        python main.py --replay "D:\\path\\Example (10).csv" --lei 1 --ratio 0.19

    返回：0=已复现；2=用法错误；None=不是复现请求（照常启动服务）。
    """
    args = list(argv[1:])
    path = None
    lei = 1
    ratio = 0.19
    jianju = 1.6
    i = 0
    while i < len(args):
        key = args[i]
        if key == "--replay":
            if i + 1 < len(args):
                path = args[i + 1]
            i += 2
        elif key in ("--lei", "--ratio", "--jianju") and i + 1 < len(args):
            val = args[i + 1]
            if key == "--lei":
                lei = int(val)
            elif key == "--ratio":
                ratio = float(val)
            else:
                jianju = float(val)
            i += 2
        elif key in ("-h", "--help"):
            print('用法: python main.py --replay <csv路径> [--lei 1] [--ratio 0.19] [--jianju 1.6]')
            print('      也可先 set LW_CSV_PATH=<csv路径> 再执行 python main.py --replay')
            return 2
        else:
            i += 1

    if path is None:
        path = os.environ.get("LW_CSV_PATH")
    if not path:
        print('用法: python main.py --replay <csv路径>')
        return 2

    os.environ["LW_CSV_PATH"] = path
    print("=" * 68)
    print("离线复现: %s" % path)
    print("lei=%d  ratio=%.4f  jianju=%.2f  （不联网 / 不写 Excel / 不画图）" % (lei, ratio, jianju))
    print("=" * 68)

    lw1 = luowenClass([jianju, 3, 2, ratio, lei, 100.0])
    lw1.getData()
    xd, yd = lw1.original_data
    if len(xd) > 1:
        print("点数 n=%d  x跨度=%.4f mm  dx=%.6f mm/点"
              % (len(xd), xd[-1] - xd[0], (xd[-1] - xd[0]) / (len(xd) - 1)))

    para1 = paraClass()
    # 与 run(connect1=False) 相同的缺省工况；窗口放宽，离线只复现数值、不做合格判定
    para1.luoDiGao = [300, -300, 0]
    para1.luoZhongGao = [300, -300, 0]
    para1.luoDingGao = [300, -300, 0]
    para1.luoGaoCha = [300, -300, 0]
    para1.luoJianju = [300, -300, 0]
    para1.luoJiajiao1 = [300, -300, 0]
    para1.luoJiajiao2 = [300, -300, 0]
    para1.luoJiajiao3 = [300, -300, 0]
    para1.jianju = jianju
    para1.cutD = 3
    para1.numL = 2
    para1.ratio = ratio
    para1.LeiXin = lei
    para1.tanZhen = 100.0

    if lei == 1:
        lw1.findPeakTrough()
        lw1.cutData()
        lw1.getLuoGao()
        lw1.getLuoJiajiao()
        lw1.getLuoShuiping()
        lw1.getBuchang(para1)
    else:
        lw1.DZ_2255()
        lw1.getBuchang_2055(para1)
    lw1.updataFinalResult(para1)

    print("-" * 68)
    print("上报值")
    print("  小径 DiGao    = %.4f" % lw1.sendLuoDiGao)
    print("  中径 ZhongGao = %.4f" % lw1.sendLuoZhongGao)
    print("  大径 DingGao  = %.4f" % lw1.sendLuoDingGao)
    print("  牙高差 GaoCha = %.4f" % lw1.sendLuoGaoCha)
    print("  螺距 Jianju   = %.4f" % lw1.sendLuoJianju)
    print("  夹角 J1 = %.3f   J2 = %.3f   J3 = %.3f"
          % (lw1.sendLuoJiaJiao1, lw1.sendLuoJiaJiao2, lw1.sendLuoJiaJiao3))
    if lei == 1 and getattr(lw1, "result", None) and len(lw1.result) > 4 \
            and lw1.result[3] and lw1.result[4]:
        r3, r4 = lw1.result[3], lw1.result[4]
        print("-" * 68)
        print("夹角原始分量（未上报，仅诊断）")
        print("  result[3] = [a1=%.4f, a2=%.4f, 牙型角a1+a2=%.4f]" % (r3[0], r3[1], r3[2]))
        print("  result[4] = [b1=%.4f, b2=%.4f, 牙型角b1+b2=%.4f]" % (r4[0], r4[1], r4[2]))
        print("  注意 J3 取的是 result[4][1]=%.4f，它和 J1=result[3][0]=%.4f 是同一侧半角，"
              "两者相差 %.4f°" % (r4[1], r3[0], abs(r4[1] - r3[0])))
    print("-" * 68)
    print("说明：本模式下阈值窗口被放宽，OKNG 位一定全为 1；")
    print("      这只是复现测量值，合格判定以现场 PLC 下发的窗口为准。")
    # 与 run() 里的构造逐字一致：OKNG 取整、测量值 int(x*1000) 截断（不是四舍五入）
    print("PLC 应答帧: E,%d;%s;%s"
          % (int(lw1.OKNG_All),
             ",".join(str(int(v)) for v in lw1.OKNG_Each),
             ",".join(str(int(v * 1000)) for v in (
                 lw1.sendLuoDiGao, lw1.sendLuoZhongGao, lw1.sendLuoDingGao,
                 lw1.sendLuoGaoCha, lw1.sendLuoJianju,
                 lw1.sendLuoJiaJiao1, lw1.sendLuoJiaJiao2, lw1.sendLuoJiaJiao3))))
    print("=" * 68)
    return 0


if len(sys.argv) > 1:
    _rc_replay = cli_replay(sys.argv)
    if _rc_replay is not None:
        sys.exit(_rc_replay)

if __name__ == "__main__":
    # ---------------------------------------------------------------- 兼容入口
    # 现场职责已由操作界面接管：UDP 参数监听（19967）、参数帧解析（luowen_param）、
    # 触发测量与回帧都在 luowen_ui.py 的进程里完成，main.py 里的 main() 只作为
    # 兼容/应急通道保留。
    #
    # 三种用法：
    #   1) 不带参数   → 优先起操作界面（页面接管全部功能），界面起不来再退回旧循环
    #   2) LW_LEGACY_MAIN=1 → 强制走旧循环（现场排障、且界面没在跑时才用）
    #   3) 带命令行参数 → 保持原有 cli_replay 行为（上面已处理并退出）
    #
    # 注意：旧循环和页面都绑 19967，**不能同时跑**，否则后绑的一方 bind 失败。
    if os.environ.get("LW_LEGACY_MAIN", "").strip() in ("1", "true", "TRUE", "yes"):
        print("LW_LEGACY_MAIN=1：按旧方式运行 main() 的 UDP 循环")
        main()
    else:
        try:
            import luowen_ui
        except Exception as _e:
            print("操作界面模块不可用（%s: %s），退回旧循环"
                  % (_e.__class__.__name__, _e))
            main()
        else:
            print("统一入口：启动螺纹检测操作界面"
                  "（UDP 监听/参数解析/测量均在此进程）")
            print("如需旧循环：设置环境变量 LW_LEGACY_MAIN=1 后重跑")
            sys.exit(luowen_ui.main([]))


# pyinstaller -F main.py  打包程序
