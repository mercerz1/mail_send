# -*- coding: utf-8 -*-
"""收件人高效索引：精确哈希索引 + 布隆过滤器快速否定。

设计目标（万级/十万级收件人）：

- 去重与存在性判断必须 100% 准确，不能因布隆误判漏掉真实收件人；
- 精确字典是唯一事实来源，布隆过滤器只用于“肯定不存在”的快速路径，
  位图判定可能存在时再回查精确字典，因此不会产生误判去重；
- 小名单（默认少于 256 个）只使用精确字典，避免位图额外开销；
- 大名单按目标误判率自动计算位图大小与哈希次数，额外内存约
  1.2 字节/条（1% 误判率下十万条约 120KB；容量按 2 倍增长，实测约
  158KB），精确索引本身仍是去重与查找的唯一依据。
"""
import hashlib
import math
import sys

__all__ = ['RecipientIndex', 'dedupe_emails']


class RecipientIndex:
    """精确去重 + 布隆过滤器的混合收件人索引。"""

    BLOOM_THRESHOLD = 256
    TARGET_FALSE_POSITIVE = 0.01
    MAX_HASHES = 8

    def __init__(self, items=None, threshold=None, target_fp=None):
        self._exact = {}
        self._bits = None
        self._bit_count = 0
        self._hash_count = 0
        self._bloom_capacity = 0
        self._threshold = max(1, int(
            self.BLOOM_THRESHOLD if threshold is None else threshold))
        target_fp = (self.TARGET_FALSE_POSITIVE
                     if target_fp is None else float(target_fp))
        self._target_fp = min(max(target_fp, 0.0001), 0.5)
        for item in items or []:
            if isinstance(item, dict):
                self.add(item, item.get('email'))
            else:
                self.add(item)

    @staticmethod
    def normalize(email):
        return str(email or '').strip().lower()

    def __len__(self):
        return len(self._exact)

    def __contains__(self, email):
        return self.contains(email)

    def add(self, entry, email=None):
        """加入条目；邮箱已存在返回 False，保持首次出现的显示条目。"""
        key = self.normalize(email if email is not None else entry)
        if not key or key in self._exact:
            return False
        self._exact[key] = entry if entry is not None else email
        if self._bits is not None:
            if len(self._exact) > self._bloom_capacity:
                self._build_bloom(len(self._exact) * 2)
            else:
                self._set_bits(key)
        elif len(self._exact) >= self._threshold:
            self._build_bloom(max(self._threshold * 2, len(self._exact)))
        return True

    def contains(self, email):
        """判断邮箱是否存在；布隆过滤器只能快速否定，最终以精确索引为准。"""
        key = self.normalize(email)
        if not key:
            return False
        if self._bits is not None and not self._bloom_contains(key):
            return False
        return key in self._exact

    def lookup(self, email):
        """返回首次加入时的显示条目；不存在返回 None。"""
        key = self.normalize(email)
        if not key:
            return None
        return self._exact.get(key)

    def stats(self):
        """返回索引规模与内存估算，便于运行期观察。"""
        entries = len(self._exact)
        bit_count = self._bit_count
        if bit_count and entries:
            rate = (1.0 - math.exp(
                -self._hash_count * entries / float(bit_count))) ** self._hash_count
        else:
            rate = 0.0
        return {
            'entries': entries,
            'bloom_enabled': bit_count > 0,
            'bit_count': bit_count,
            'hash_count': self._hash_count,
            'bloom_bytes': len(self._bits) if self._bits is not None else 0,
            'false_positive_rate': rate,
            'memory_bytes': (sys.getsizeof(self._bits)
                             if self._bits is not None else 0)
                            + sys.getsizeof(self._exact),
        }

    def _build_bloom(self, capacity=None):
        entries = max(int(capacity or len(self._exact)), len(self._exact), 1)
        self._bloom_capacity = entries
        bit_count = int(math.ceil(
            -entries * math.log(self._target_fp) / (math.log(2) ** 2)))
        self._bit_count = max(64, bit_count)
        self._hash_count = max(1, min(
            self.MAX_HASHES,
            int(round(self._bit_count / float(entries) * math.log(2)))))
        self._bits = bytearray((self._bit_count + 7) // 8)
        for key in self._exact:
            self._set_bits(key)

    def _set_bits(self, key):
        digest = hashlib.blake2b(
            key.encode('utf-8'), digest_size=16,
            person=b'recipient').digest()
        for index in self._indexes(digest):
            self._bits[index >> 3] |= 1 << (index & 7)

    def _bloom_contains(self, key):
        digest = hashlib.blake2b(
            key.encode('utf-8'), digest_size=16,
            person=b'recipient').digest()
        for index in self._indexes(digest):
            if not (self._bits[index >> 3] & (1 << (index & 7))):
                return False
        return True

    def _indexes(self, digest):
        first = int.from_bytes(digest[:8], 'little')
        second = int.from_bytes(digest[8:], 'little') or 0x9E3779B97F4A7C15
        for step in range(self._hash_count):
            yield (first + step * second + (step * step - step) // 2) \
                % self._bit_count


def dedupe_emails(values):
    """按邮箱精确去重并保持首次顺序，返回 ``(唯一列表, 重复列表)``。"""
    index = RecipientIndex()
    unique = []
    duplicates = []
    for raw in values or []:
        email = raw.get('email') if isinstance(raw, dict) else raw
        key = RecipientIndex.normalize(email)
        if not key:
            continue
        if index.contains(key):
            duplicates.append(raw)
            continue
        index.add(raw, key)
        unique.append(raw)
    return unique, duplicates
