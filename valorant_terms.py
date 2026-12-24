# -*- coding: utf-8 -*-
"""无畏契约（VALORANT）术语特化：特工 / 技能 / 枪械的中·日·英官方名称。

三处生效（仅游戏场景且 valorant_terms 开关打开时）：
1. 提示词：把精简术语表追加到 Live 翻译与整句重译的 systemInstruction；
2. 识别偏置：把日/英术语加入 transcribe-live 的 customVocabulary；
3. 输出校正：外翻中把未翻译的英文/片假名特工与枪械名替换成中文官方名；
   中翻外（日语）把残留的中文/英文名替换成日语常用名。
"""
import re

# 官方名称取自 valorant-api.com 多语言数据（2026-12）；新特工随版本更新补充
AGENTS = [
    ('KAY/O', 'K/O', 'KAY/O'),
    ('Gekko', '盖可', 'ゲッコー'),
    ('Fade', '黑梦', 'フェイド'),
    ('Breach', '铁臂', 'ブリーチ'),
    ('Deadlock', '钢锁', 'デッドロック'),
    ('Tejo', '钛狐', 'テホ'),
    ('Raze', '雷兹', 'レイズ'),
    ('Chamber', '尚勃勒', 'チェンバー'),
    ('Skye', '斯凯', 'スカイ'),
    ('Cypher', '零', 'サイファー'),
    ('Sova', '猎枭', 'ソーヴァ'),
    ('Miks', '迷核', 'ミクス'),
    ('Killjoy', '奇乐', 'キルジョイ'),
    ('Harbor', '海神', 'ハーバー'),
    ('Vyse', '维斯', 'ヴァイス'),
    ('Viper', '蝰蛇', 'ヴァイパー'),
    ('Hush', '遐思', 'ハッシュ'),
    ('Phoenix', '不死鸟', 'フェニックス'),
    ('Veto', '禁灭', 'ヴィトー'),
    ('Astra', '星礈', 'アストラ'),
    ('Brimstone', '炼狱', 'ブリムストーン'),
    ('Iso', '壹决', 'アイソ'),
    ('Clove', '暮蝶', 'クローヴ'),
    ('Neon', '霓虹', 'ネオン'),
    ('Yoru', '夜露', 'ヨル'),
    ('Waylay', '幻棱', 'ウェイレイ'),
    ('Sage', '贤者', 'セージ'),
    ('Reyna', '芮娜', 'レイナ'),
    ('Omen', '幽影', 'オーメン'),
    ('Jett', '捷风', 'ジェット'),
]

WEAPONS = [
    ('Odin', '奥丁', 'オーディン'),
    ('Ares', '战神', 'アレス'),
    ('Vandal', '狂徒', 'ヴァンダル'),
    ('Warden', '悍狼', 'ウォーデン'),
    ('Bulldog', '獠犬', 'ブルドッグ'),
    ('Phantom', '幻影', 'ファントム'),
    ('Judge', '判官', 'ジャッジ'),
    ('Bucky', '雄鹿', 'バッキー'),
    ('Frenzy', '狂怒', 'フレンジー'),
    ('Classic', '标配', 'クラシック'),
    ('Bandit', '追猎', 'バンディット'),
    ('Ghost', '鬼魅', 'ゴースト'),
    ('Sheriff', '正义', 'シェリフ'),
    ('Shorty', '短炮', 'ショーティー'),
    ('Operator', '冥驹', 'オペレーター'),
    ('Guardian', '戍卫', 'ガーディアン'),
    ('Outlaw', '莽侠', 'アウトロー'),
    ('Marshal', '飞将', 'マーシャル'),
    ('Spectre', '骇灵', 'スペクター'),
    ('Stinger', '蜂刺', 'スティンガー'),
]

# 常用技能/战术叫法：(中文, 日语, 英语)
TACTICAL = [
    ('烟', 'スモーク', 'smoke'),
    ('闪光', 'フラッシュ', 'flash'),
    ('燃烧弹', 'モロトフ', 'molly'),
    ('大招', 'ウルト', 'ult'),
    ('侦察箭', 'リコンボルト', 'recon bolt'),
    ('无人机', 'ドローン', 'drone'),
    ('摄像头', 'スパイカメラ', 'camera'),
    ('炮台', 'タレット', 'turret'),
    ('陷阱', 'トラップ', 'trap'),
    ('地雷', 'マイン', 'mine'),
    ('传送', 'テレポート', 'teleport'),
    ('加速', 'ブースト', 'boost'),
    ('减速', 'スロー', 'slow'),
    ('治疗', 'ヒール', 'heal'),
    ('复活', 'リザレクション', 'revive'),
    ('屏障', 'バリア', 'barrier'),
    ('冰墙', 'アイスウォール', 'ice wall'),
    ('火墙', 'ファイアウォール', 'fire wall'),
    ('致盲', 'ブラインド', 'blind'),
    ('眩晕', 'スタン', 'stun'),
    ('沉默', 'サイレンス', 'silence'),
    ('下包', 'スパイクを設置', 'plant'),
    ('拆包', 'スパイクを解除', 'defuse'),
    ('爆能器', 'スパイク', 'spike'),
    ('转点', 'ローテート', 'rotate'),
    ('回防', 'リテイク', 'retake'),
    ('掩护', '援護', 'cover'),
    ('一个敌人', '敵一人', 'one enemy'),
]

# 常见误译/旧译/黑话 → 中文官方名（仅在游戏术语特化开启时做校正）
ZH_ALIASES = {
    '疾风': '捷风',
    '杰特': '捷风',
    '捷特': '捷风',
    '赛奇': '贤者',
    '欧门': '幽影',
    '奥门': '幽影',
    '赛弗': '零',
    '炸弹妹': '雷兹',
    '钢索': '钢锁',
    '毒蛇': '蝰蛇',
    '尚博勒': '尚勃勒',
    '暴徒': '狂徒',
    '幻象': '幻影',
    '恶灵': '骇灵',
    '刺针': '蜂刺',
    '重炮': '雄鹿',
    '大狙': '冥驹',
    '小狙': '飞将',
}

# 日语里常见的英语/中文残留 → 日语官方/常用名
JA_ALIASES = {
    '疾风': 'ジェット',
    '杰特': 'ジェット',
    '捷特': 'ジェット',
    '赛奇': 'セージ',
    '欧门': 'オーメン',
    '奥门': 'オーメン',
    '赛弗': 'サイファー',
    '炸弹妹': 'レイズ',
    '钢索': 'デッドロック',
    '毒蛇': 'ヴァイパー',
    '尚博勒': 'チェンバー',
    '暴徒': 'ヴァンダル',
    '幻象': 'ファントム',
    '恶灵': 'スペクター',
    '刺针': 'スティンガー',
    '重炮': 'バッキー',
    '大狙': 'オペレーター',
    '小狙': 'マーシャル',
}


def _word_re(names):
    escaped = sorted({re.escape(n) for n in names if n}, key=len, reverse=True)
    if not escaped:
        return None
    return re.compile(r'(?<![A-Za-z0-9])(' + '|'.join(escaped) + r')(?![A-Za-z0-9])', re.IGNORECASE)


_EN_TO_ZH = {en: zh for en, zh, _ in AGENTS + WEAPONS}
_EN_TO_JA = {en: ja for en, _, ja in AGENTS + WEAPONS}
_ZH_TO_JA = {zh: ja for _, zh, ja in AGENTS + WEAPONS}
_JA_TO_ZH = {ja: zh for _, zh, ja in AGENTS + WEAPONS}
_JA_TO_EN = {ja: en for en, _, ja in AGENTS + WEAPONS}
_ZH_TO_EN = {zh: en for en, zh, _ in AGENTS + WEAPONS}
_EN_RE = _word_re(_EN_TO_ZH.keys())


def _en_sub(text, mapping, flags=0):
    if not text or _EN_RE is None:
        return text
    table = {k.upper(): v for k, v in mapping.items()}

    def repl(m):
        v = table.get(m.group(1).upper())
        return v if v else m.group(0)

    return _EN_RE.sub(repl, text)


def normalize_zh(text):
    """外翻中译文：英文/片假名特工枪械与常见误译 → 中文官方名。"""
    if not text:
        return text
    t = _en_sub(text, _EN_TO_ZH)
    for ja, zh in _JA_TO_ZH.items():
        if ja != zh and ja in t:
            t = t.replace(ja, zh)
    for wrong, right in ZH_ALIASES.items():
        if wrong in t and wrong != right:
            t = t.replace(wrong, right)
    return t


def normalize_ja(text):
    """中翻外（日语译文）：中文/英文残留 → 日语官方名。"""
    if not text:
        return text
    t = _en_sub(text, _EN_TO_JA)
    for zh, ja in _ZH_TO_JA.items():
        if zh in t and zh != ja:
            t = t.replace(zh, ja)
    for wrong, right in JA_ALIASES.items():
        if wrong in t and wrong != right:
            t = t.replace(wrong, right)
    return t


def normalize_en(text):
    """译成英语时：中文/片假名残留 → 英文官方名。"""
    if not text:
        return text
    t = text
    for zh, en in _ZH_TO_EN.items():
        if zh in t:
            t = t.replace(zh, en)
    for ja, en in _JA_TO_EN.items():
        if ja in t:
            t = t.replace(ja, en)
    return t


def _join_zh():
    agents = '，'.join(f'{ja}/{en}→{zh}' for en, zh, ja in AGENTS)
    weapons = '，'.join(f'{ja}/{en}→{zh}' for en, zh, ja in WEAPONS)
    tactics = '，'.join(f'{ja}/{en}→{zh}' for zh, ja, en in TACTICAL)
    return agents, weapons, tactics


def prompt_block_zh():
    """外翻中（以及整句重译）用的术语表提示词。"""
    agents, weapons, tactics = _join_zh()
    return (
        '【无畏契约术语特化】以下是本游戏官方中文译名，听到日语片假名或英文时务必使用对应中文名，'
        '不要音译、不要换用其他叫法：\n'
        f'特工：{agents}\n'
        f'枪械：{weapons}\n'
        f'技能与报点：{tactics}'
    )


def prompt_block_ja():
    """中翻外（译成日语）用的术语表提示词。"""
    agents = '，'.join(f'{zh}/疾风/{en}→{ja}' if zh == '捷风' else f'{zh}/{en}→{ja}' for en, zh, ja in AGENTS)
    weapons = '，'.join(f'{zh}/{en}→{ja}' for en, zh, ja in WEAPONS)
    tactics = '，'.join(f'{zh}/{en}→{ja}' for zh, ja, en in TACTICAL)
    return (
        '【无畏契约术语特化】以下是本游戏日语常用名，中文里提到特工、枪械、技能或报点时务必使用对应日语写法，'
        '不要保留中文名或英文名：\n'
        f'特工：{agents}\n'
        f'枪械：{weapons}\n'
        f'技能与报点：{tactics}'
    )


def prompt_block_en():
    """中翻外（译成英语）用的术语表提示词。"""
    agents = '，'.join(f'{zh}/{ja}→{en}' for en, zh, ja in AGENTS)
    weapons = '，'.join(f'{zh}/{ja}→{en}' for en, zh, ja in WEAPONS)
    tactics = '，'.join(f'{zh}/{ja}→{en}' for zh, ja, en in TACTICAL)
    return (
        '【VALORANT terminology】Use the official English names below when the speaker mentions '
        'these agents, weapons, abilities, or callouts:\n'
        f'Agents: {agents}\n'
        f'Weapons: {weapons}\n'
        f'Abilities & callouts: {tactics}'
    )


def prompt_block(target_lang='zh-CN'):
    if target_lang == 'zh-CN' or target_lang == 'zh':
        return prompt_block_zh()
    if target_lang == 'ja-JP' or target_lang == 'ja':
        return prompt_block_ja()
    if target_lang == 'en-US' or target_lang == 'en':
        return prompt_block_en()
    return ''


def normalize_for_target(text, target_lang='zh-CN'):
    if target_lang == 'zh-CN' or target_lang == 'zh':
        return normalize_zh(text)
    if target_lang == 'ja-JP' or target_lang == 'ja':
        return normalize_ja(text)
    if target_lang == 'en-US' or target_lang == 'en':
        return normalize_en(text)
    return text


# 中文语音识别的常见报点口语（只加正确写法；词表最多 1000 词）
ZH_ASR_EXTRA = [
    "站一下", "别急", "慢点", "等一下", "进点", "清点", "守点", "架点", "架枪", "架后路",
    "后面有人", "绕后", "绕后路", "单向烟", "封烟", "给烟", "给个烟", "给个闪", "给火",
    "残血", "大残", "满血", "一滴血", "一滴", "补枪", "拉枪", "换弹", "起枪", "强起",
    "半甲", "全甲", "重甲", "轻甲", "长枪", "短枪", "手枪局", "鸟狙", "起把大狙",
    "A点", "B点", "C点", "A大", "B大", "A小", "B小", "中门", "A连", "B连", "警家", "匪家",
    "出生点", "二楼", "一楼", "浴室", "管道", "车库", "市场", "塔楼", "通道", "门口", "箱子",
    "高台", "包点", "厨房", "大厅", "走廊", "窗户", "平台", "斜坡", "中路", "主道", "后路",
    "侧身", "屁股", "帮我架", "掩护我", "打A", "打B", "去A", "去B", "摸A", "摸B", "集合",
    "跟我", "支援", "小心", "有人", "来了", "别冲", "别进", "一起", "回头", "撤",
]

# 同音/近音误听纠正（只修明显不成词的误听，不碰正常搭配）
_ASR_ZH_FIXES = [
    ("杰风", "捷风"), ("洁风", "捷风"), ("截风", "捷风"),
    ("名驹", "冥驹"), ("亥灵", "骇灵"), ("害灵", "骇灵"),
    ("诡魅", "鬼魅"), ("铁壁", "铁臂"), ("加后路", "架后路"),
    ("这局棋起", "这局起"), ("起把大局", "起把大狙"), ("把大局", "把大狙"),
    ("这局棋", "这局起"),
]


def clean_asr_zh(text):
    """中翻外识别结果里明显的同音误听纠正（保留原句其余部分）。"""
    if not text:
        return text
    t = text
    for wrong, right in _ASR_ZH_FIXES:
        if wrong in t:
            t = t.replace(wrong, right)
    return t


def asr_vocab_zh():
    """给中文语音识别（中翻外）的自定义词表：中文特工/枪械/技能叫法。"""
    out = []
    seen = set()
    for _en, zh, _ja in AGENTS:
        if zh not in seen:
            seen.add(zh)
            out.append(zh)
    for _en, zh, _ja in WEAPONS:
        if zh not in seen:
            seen.add(zh)
            out.append(zh)
    for zh, _ja, _en in TACTICAL:
        if zh not in seen:
            seen.add(zh)
            out.append(zh)
    for wrong in ZH_ALIASES:
        if wrong not in seen:
            seen.add(wrong)
            out.append(wrong)
    for word in ZH_ASR_EXTRA:
        if word and word not in seen:
            seen.add(word)
            out.append(word)
    return out


def asr_vocab():
    """给 transcribe-live 的自定义词表：日/英特工、枪械和常用技能叫法。"""
    out = []
    seen = set()
    for en, _zh, ja in AGENTS:
        for w in (ja, en):
            key = w.lower()
            if key not in seen:
                seen.add(key)
                out.append(w)
    for en, _zh, ja in WEAPONS:
        for w in (ja, en):
            key = w.lower()
            if key not in seen:
                seen.add(key)
                out.append(w)
    for _zh, ja, en in TACTICAL:
        for w in (ja, en):
            key = w.lower()
            if key not in seen and len(w) > 2:
                seen.add(key)
                out.append(w)
    return out
