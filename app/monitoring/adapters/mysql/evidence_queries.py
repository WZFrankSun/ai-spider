from sqlalchemy import func, literal, or_


def filename_filters(column, filenames: set[str]):
    """按文件名分批缩小候选范围，调用方再核对完整路径和归属。"""
    normalized = func.lower(literal("/") + func.replace(column, "\\", "/"))
    names = sorted({name.lower() for name in filenames})
    for start in range(0, len(names), 100):
        yield or_(*(normalized.endswith("/" + name, autoescape=True) for name in names[start:start + 100]))
