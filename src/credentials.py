# -*- coding: utf-8 -*-
"""凭证管理：集中负责定位和读取各答案来源的 API 凭证。

从 smart_relay 抽出，目的：
1. 让「读取凭证」与「网络调用 / HTTP 服务」解耦，模块可在无网络环境单独测试；
2. 供 providers 包复用，避免凭证逻辑散落在多个适配器里。

凭证文件既可以放在本目录（答题系统），也可以放在上一级包根目录。
2026-12-16 增 Windows DPAPI 加密支持（ctypes，纯标准库）：密文文件首行带
OCSDPAPI1 标记，读取侧自动识别；明文文件照常读并提示迁移，绝不因升级而阻断启动。
"""
import base64
import ctypes
import os
import secrets
import sys

# 本模块位于「答题系统」目录，与 smart_relay 同级，故 __file__ 所在目录即 BASE
BASE = os.path.dirname(os.path.abspath(__file__))
CRED_FILES = ("zhipu_key.txt", "yanxi_token.txt", "deepseek_key.txt")
MAGIC = "OCSDPAPI1"
_IS_WINDOWS = (os.name == "nt")
_WARNED = set()


class CredentialError(Exception):
    """凭证加解密失败（平台不支持、密文损坏/被篡改、不属于当前 Windows 用户）。"""


# ---------- Windows DPAPI（ctypes） ----------

class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _api(name):
    try:
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    except Exception as e:                      # pragma: no cover - 非 Windows 不进这里
        raise CredentialError("DPAPI 不可用：%s" % e)
    if name == "protect":
        fn = crypt32.CryptProtectData
        fn.argtypes = [ctypes.POINTER(_DATA_BLOB), ctypes.c_wchar_p,
                       ctypes.POINTER(_DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p,
                       ctypes.c_uint32, ctypes.POINTER(_DATA_BLOB)]
    else:
        fn = crypt32.CryptUnprotectData
        fn.argtypes = [ctypes.POINTER(_DATA_BLOB), ctypes.c_void_p,
                       ctypes.POINTER(_DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p,
                       ctypes.c_uint32, ctypes.POINTER(_DATA_BLOB)]
    fn.restype = ctypes.c_bool
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    return fn, kernel32.LocalFree


def _input_blob(data):
    raw = bytes(data)
    buf = ctypes.create_string_buffer(raw, len(raw) or 1)
    blob = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    return blob, buf


def dpapi_encrypt(data):
    """用当前 Windows 用户的 DPAPI 密钥加密 bytes，返回密文 bytes。"""
    if not _IS_WINDOWS:
        raise CredentialError("DPAPI 仅支持 Windows；当前平台为 %s" % sys.platform)
    fn, local_free = _api("protect")
    blob, _buf = _input_blob(data)
    out = _DATA_BLOB()
    # CRYPTPROTECT_UI_FORBIDDEN=1：后台服务里不能弹系统密码框
    ok = fn(ctypes.byref(blob), None, None, None, None, 1, ctypes.byref(out))
    if not ok:
        raise CredentialError("DPAPI 加密失败（WinError %d）" % ctypes.get_last_error())
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        local_free(ctypes.cast(out.pbData, ctypes.c_void_p))


def dpapi_decrypt(blob_bytes):
    """解密 dpapi_encrypt 的密文；密文被篡改/换机器/换用户时抛 CredentialError。"""
    if not _IS_WINDOWS:
        raise CredentialError("DPAPI 仅支持 Windows；当前平台为 %s" % sys.platform)
    fn, local_free = _api("unprotect")
    blob, _buf = _input_blob(blob_bytes)
    out = _DATA_BLOB()
    ok = fn(ctypes.byref(blob), None, None, None, None, 0, ctypes.byref(out))
    if not ok:
        raise CredentialError("DPAPI 解密失败（密文被篡改或不属于当前 Windows 用户）")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        local_free(ctypes.cast(out.pbData, ctypes.c_void_p))


# ---------- 文件格式：明文 / OCSDPAPI1+base64 ----------

def is_encrypted(path):
    try:
        with open(path, "rb") as f:
            head = f.read(len(MAGIC) + 2)
        return _cipher_body(head) is not None
    except OSError:
        return False


def _cipher_body(blob):
    mark = MAGIC.encode("ascii")
    if not blob.startswith(mark):
        return None
    rest = blob[len(mark):]
    if rest.startswith(b"\r\n"):
        return rest[2:]
    if rest.startswith(b"\n"):
        return rest[1:]
    return None


def encrypt_bytes(data):
    """把原文 bytes 编成可写入 txt 的 ASCII 文本：首行标记 + base64 密文。"""
    ct = dpapi_encrypt(bytes(data))
    return (MAGIC + "\n" + base64.b64encode(ct).decode("ascii") + "\n").encode("ascii")


def decrypt_bytes(raw):
    """识别并解出原文 bytes；明文原样返回 (原bytes, False)，密文返回 (明文, True)。"""
    blob = bytes(raw)
    body_raw = _cipher_body(blob)
    if body_raw is None:
        return blob, False
    body = body_raw.strip()
    try:
        ct = base64.b64decode(body, validate=True)
    except Exception:
        raise CredentialError("凭证密文格式损坏（base64 无法解码）")
    return dpapi_decrypt(ct), True


def _atomic_write_bytes(path, payload):
    """用带 pid/随机后缀的临时文件写盘，fsync 后原子替换，失败清掉临时文件。"""
    path = os.path.abspath(path)
    directory = os.path.dirname(path) or "."
    tmp = os.path.join(
        directory,
        ".%s.%d.%s.tmp" % (os.path.basename(path), os.getpid(), secrets.token_hex(4)),
    )
    try:
        with open(tmp, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass


def encrypt_write(path, text):
    """原子地写入 DPAPI 加密的凭证文件。"""
    payload = encrypt_bytes(str(text).encode("utf-8"))
    _atomic_write_bytes(path, payload)


def write_secret(path, text):
    """按平台写凭证：Windows 用 DPAPI 密文，非 Windows 原子明文；写后回读校验。

    返回值固定为 True；写入/加密/回读失败抛 CredentialError 或 OSError，由调用方
    显示可读错误，绝不静默吞掉。
    """
    value = str(text).strip()
    if not value:
        raise CredentialError("凭证内容不能为空")
    if _IS_WINDOWS:
        payload = encrypt_bytes(value.encode("utf-8"))
    else:
        payload = value.encode("utf-8")
    _atomic_write_bytes(path, payload)
    try:
        with open(path, "rb") as f:
            data, _encrypted = decrypt_bytes(f.read())
        got = data.decode("utf-8-sig").strip()
    except Exception as e:
        raise CredentialError("凭证写入后回读失败：%s" % e)
    if got != value:
        raise CredentialError("凭证写入后回读不一致：%s" % os.path.basename(path))
    return True


def remove_secret(path):
    """删除凭证文件；本来就不存在也算成功。"""
    try:
        os.remove(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def decrypt_read(path):
    """读取凭证文件：密文自动解密，明文照常返回（并打印一行迁移建议）。"""
    with open(path, "rb") as f:
        raw = f.read()
    data, encrypted = decrypt_bytes(raw)
    if not encrypted:
        if path not in _WARNED:
            _WARNED.add(path)
            print("【建议迁移】%s 目前是明文存储，可运行 "
                  "py -3.11 答题系统\\credentials.py --migrate 改为 DPAPI 加密。"
                  % os.path.basename(path))
    return data.decode("utf-8-sig").strip()


def find_cred(name):
    """返回凭证文件的绝对路径：依次在本目录、上一级包根目录查找，都没有就给默认路径。"""
    for d in (BASE, os.path.dirname(BASE)):
        p = os.path.join(d, name)
        if os.path.exists(p):
            return p
    return os.path.join(BASE, name)


def load_zhipu_key(required=True):
    """读取智谱 API Key（明文/DPAPI 密文都认）。

    required=True（启动主服务时）：找不到文件或内容为空时打印提示并 SystemExit，
    保持与历史行为完全一致。required=False（测试/工具场景）：不抛异常，返回 None。
    密文解不开时只给可读报错，不把 traceback 甩给用户。
    """
    p = find_cred("zhipu_key.txt")
    if not os.path.exists(p):
        if not required:
            return None
        print("【缺少凭证】没有找到 zhipu_key.txt。")
        print("请先按「第一步」注册智谱、把你自己的 API Key 存成 zhipu_key.txt"
              "（放在包根目录，和 README 同一层），再启动小管家。")
        raise SystemExit(1)
    try:
        k = decrypt_read(p)
    except CredentialError as e:
        if not required:
            print("【凭证读取失败】zhipu_key.txt：%s" % e)
            return None
        print("【凭证读取失败】zhipu_key.txt：%s" % e)
        print("请用原 Windows 用户重新生成，或把明文 Key 重新保存为 zhipu_key.txt。")
        raise SystemExit(1)
    if not k:
        if not required:
            return None
        print("【凭证为空】zhipu_key.txt 里没有内容，请重新粘贴你的智谱 API Key 后再启动。")
        raise SystemExit(1)
    return k


def read_yanxi_token():
    """读取言溪 token；文件不存在/为空/解不开返回 None（可选来源，永不阻断启动）。"""
    p = find_cred("yanxi_token.txt")
    if not os.path.exists(p):
        return None
    try:
        return decrypt_read(p) or None
    except CredentialError as e:
        print("【凭证读取失败】yanxi_token.txt：%s（言溪本次视为未配置）" % e)
        return None


def migrate_dir(directory):
    """把指定目录下的明文凭证加密覆盖；已是密文/不存在则跳过。返回 (迁移列表, 跳过列表)。"""
    migrated, skipped = [], []
    for name in CRED_FILES:
        p = os.path.join(directory, name)
        if not os.path.exists(p):
            continue
        if is_encrypted(p):
            skipped.append(name)
            continue
        with open(p, "rb") as f:
            raw = f.read()
        if not raw.strip():
            skipped.append(name)
            continue
        # 先验一遍能解回原文再覆盖，避免写出读不回来的死文件
        plain = raw.decode("utf-8-sig").strip()
        encrypt_write(p, plain)
        if decrypt_read(p) != plain:
            raise CredentialError("迁移后回读不一致：%s" % name)
        migrated.append(name)
    return migrated, skipped


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--migrate" in argv:
        if _IS_WINDOWS is False or os.name != "nt":
            print("【跳过】DPAPI 仅支持 Windows，当前平台为 %s，未改动任何文件。" % sys.platform)
            return 2
        directory = BASE
        if "--dir" in argv:
            i = argv.index("--dir")
            if i + 1 < len(argv):
                directory = argv[i + 1]
        try:
            migrated, skipped = migrate_dir(directory)
        except CredentialError as e:
            print("【迁移失败】%s" % e)
            return 1
        print("目录：%s" % directory)
        print("已加密：%s" % (", ".join(migrated) if migrated else "（无）"))
        print("跳过（已加密/不存在/空）：%s" % (", ".join(skipped) if skipped else "（无）"))
        return 0
    print("凭证工具：py -3.11 答题系统\\credentials.py --migrate [--dir 目录]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())