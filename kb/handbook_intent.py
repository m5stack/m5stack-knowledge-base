"""Recognise acceptance questions whose topic alone would look like a product spec."""

from __future__ import annotations

import re
from functools import lru_cache

# Require both a measurement context and a question about its procedure,
# interpretation or limit. A named board, metric or interface alone is weak.
_METRIC = re.compile(
    r"误差|精度|偏差|角差|航向|时限|走时|时钟|帧率|距离|时延|延迟|反应时间|"
    r"吞吐|速率|测速|读写速度|插拔|丢包|覆盖|兼容性|冲突|引脚复用|独立寻址|"
    r"带载|负载|满载|老化|恒流|温度|供电|功耗|电流|纹波|压降|过冲|峰峰值|"
    r"唤醒|深睡|闹钟|冷启|热启|首定位|开机时间|指纹|错误率|出错率|"
    r"烧录|复位|回读|校验|扫频|频段|功率档|回传音频|音频回传|驻波|音量|"
    r"边框|像素|静置|静止|参考源|对测|比对|校准|对照组|采样|量程|"
    r"检出率|检出限|灵敏度|寿命|稳定性|阈值|屏蔽|衰减|阻抗|信噪比|防护等级|"
    r"按键|电源键|功能键|实体键|拨杆|开关|按法|佩戴|心率|电池仓|拆装|弹力|"
    r"装配|安装|防护|载荷|磁吸|模具|尺寸|公差|枚举|通断|断网|供电|切断|恢复|"
    r"耳机|异响|声压|灯光|明暗|亮度|振动|堵转|电阻|触点|频谱|主频|干涉|信号脚|"
    r"\b(?:emi|emc|gpio|i2c|spi|mcu|ext|usb|cpu)\b|"
    r"\b(?:iperf\d?|aec|gnss|rtc|adc|uwb|tof|imu|psram|reset|pt\d+|ec[o0]2)\b",
    re.ASCII | re.IGNORECASE,
)
_METHOD = re.compile(
    r"怎么(?:判|算|卡|填|标|统计|量|验|取)|如何(?:判|统计|计算|计时|测量|验|取值)|"
    r"按(?:哪|谁|什么)|以(?:谁|哪个|什么)为准|算(?:过|通过|达标)|怎么算|怎样才算|"
    r"(?:能|要|该|需|得|怎么|如何|才|分别|对照)验|验(?:过|到|什么|多少|哪)|"
    r"测(?:多久|几|多少|哪些|几轮)|怎么处理|怎么记录|怎么覆盖|填(?:哪|什么|多少)|"
    r"有哪些要求|(?:有啥|有什么|覆盖|怎样的|什么|有无)要求|通[过用]条件|"
    r"门槛|限值|规定|条文|明确(?:要求|写|给)|参考多少|不适用|最高允许|最低要求|"
    r"须(?:复核|查|测)|得(?:检查|测|排除|验|查)|如何检查|算.{0,3}问题|能放行|能过吗|"
    r"硬时限|有无时限|验法|测试组|验收阶段|误切换|怎么收|判据|按什么标准|哪项标准|适配标准|有说法|必须|要不要|可靠不可靠|"
    r"(?:按|拧|装|拆|重复|测)几次|验法|要留|要记|注明|追溯|限值线|分开.{0,5}(?:验|查|看|说|捋)|"
    r"(?:该|得|要)(?:进|看到|进入|有|看|测|复核|排查).{0,15}(?:内容|状态|动作|现象|异常|数据|哪)|"
    r"跟什么对|跟谁核对|有.{0,6}要求|哪项要求|的要求|上限|下限|容许|允许(?:到|偏|误差)|掐表|计时|达标|误判|"
    r"要离多远|要求多远|最[宽窄大小长短]能差|要(?:做|扫频|测试)|有何限制|"
    r"(?:做|测|查|对比|同时).{0,20}(?:前后|几个|几轮|多少次|要不要|应该|分别|哪些|冲突)",
)
# A call to a development tool or a file request cannot be redirected on
# the strength of loose terms like "measure" or "limit".
_DEVELOPMENT = re.compile(
    r"下载|测试服务|测试中心|仿真器|申请权限|第\s*\d+\s*页|引脚图|原理图|取件|采购|报价|源代码|教程|"
    r"怎么实现|怎么开发|(?:如何|怎么)写代码|编程|开发环境|示例代码|知识库|接口调用|"
    r"\b(?:api|sdk|mcp|uiflow\d?|micropython|arduino|idf|datasheet|python|pdf)\b",
    re.ASCII | re.IGNORECASE,
)


_SUPPORT = re.compile(
    r"售后|服务中心|报修|返修|维修进度|服务工单|(?:申请|预约|排队|取消).{0,12}测试|"
    r"测试.{0,12}(?:预约|排队|排期)|(?:工单|任务).{0,12}(?:排队|进度|取消|撤回)|"
    r"\b(?:service centre|service center|repair request|support ticket|test reservation)\b",
    re.ASCII | re.IGNORECASE,
)
_PROGRAM = re.compile(
    r"\b(?:arduino|micropython|python|sdk|esp[- ]?idf|javascript)\b.{0,26}"
    r"(?:库|示例|回调|监听|事件|代码|\b(?:example|code|library|callback|function|event)\b)",
    re.ASCII | re.IGNORECASE,
)
_PRODUCT_FILE = re.compile(
    r"原理图|电路图|采样电路|检测电路|滤波电路|接线图|图纸下载|压缩包|\.zip\b|"
    r"(?:pdf|附件|原件).{0,12}(?:在哪|哪找|有吗|吗|链接|下载)|"
    r"(?:给我|下载|哪里|哪有|哪里有|找下|有没有|附带|有无).{0,32}(?:pdf|附件|原件)",
    re.IGNORECASE,
)
_DEVICE_SPEC = re.compile(
    r"(?:分辨率|量程|精度|采样率|电流范围).{0,14}(?:能到|支持|多少|多高|上限|下限|规格)|"
    r"(?:支持|规格).{0,12}(?:量程|精度|分辨率|采样率)"
)
_TEST_SCOPE = re.compile(
    r"验收|验证|校准|台架|空载|测试标准|合格|审核|判据|标定|重点项|测几次|怎么测|限值"
)


def other_task(text):
    return bool(_SUPPORT.search(text) or _PROGRAM.search(text))


def device_question(text):
    return bool(
        not _TEST_SCOPE.search(text) and (_PRODUCT_FILE.search(text) or _DEVICE_SPEC.search(text))
    )


@lru_cache(maxsize=256)
def measurement(text):
    """A weak local-routing signal. Never infer the result of a real test."""
    return bool(
        len(text) <= 512
        and _METHOD.search(text)
        and _METRIC.search(text)
        and not (_DEVELOPMENT.search(text) or device_question(text) or other_task(text))
    )
