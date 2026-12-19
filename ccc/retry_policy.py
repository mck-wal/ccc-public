def limit(text):
    if not isinstance(text, str):
        raise ValueError("限制必须是字符串")
    value = text.strip()
    if not value or len(value)>2 or not value.isascii() or not value.isdecimal():
        raise ValueError("限制必须是0到20的十进制非负整数")
    result = int(value)
    if result > 20:
        raise ValueError("限制必须在0到20之间")
    return result


def decision(failures, maximum, network):
    if type(failures) is not int or failures < 1:
        raise ValueError("失败次数必须是正整数")
    if type(maximum) is not int or not 0 <= maximum <= 20:
        raise ValueError("最大重试数必须是0到20的整数")
    if type(network) is not bool:
        raise ValueError("network必须是布尔值")
    if maximum and failures > maximum:
        return True, 0
    exponent = min(failures - 1, 5) if network else min(failures, 5)
    delay = min(1800, 60 * 2 ** exponent) if network else min(600, 20 * 2 ** exponent)
    return False, delay
