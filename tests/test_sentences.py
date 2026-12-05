from ir_agent import sentences as S

def _texts(t): return [s.text for s in S.split(t)]

def test_往返不变():
    t = "第一句。第二句！\n\n格式行: 无句号\n最后一句？ "
    assert "".join(s.text + s.sep for s in S.split(t)) == t

def test_中文句末与换行():
    assert _texts("甲。乙！丙？\n丁") == ["甲。", "乙！", "丙？", "丁"]

def test_不切引号占位符URL小数缩写():
    t = "「收入增长。利润下滑。」——年报 [[industry.revenue_yoy@2025FY]] 达 3.5%，见 https://a.com/x.html 。U.S. market grew. Next."
    assert _texts(t) == ["「收入增长。利润下滑。」——年报 [[industry.revenue_yoy@2025FY]] 达 3.5%，见 https://a.com/x.html 。",
                         "U.S. market grew.", "Next."]

def test_格式行无句末标点整行一句():
    assert _texts("因子: 出货量 | 万台\n常量: 0.3") == ["因子: 出货量 | 万台", "常量: 0.3"]

def test_编号与剥号():
    n = S.numbered("甲。乙。")
    assert n == "[S1] 甲。[S2] 乙。" and S.strip_labels(n) == "甲。乙。"

def test_补丁解析_含分组():
    ps, bad = S.parse_patches("[五力·买方]\n改 S2: 新乙。\n删 S3\n增 S1后: 插入。\n增 末尾: 尾。\n乱写一行")
    assert [(p.op, p.target, p.group) for p in ps] == [("改", 2, "五力·买方"), ("删", 3, "五力·买方"),
                                                     ("增", 1, "五力·买方"), ("增", None, "五力·买方")]
    assert bad == ["无法识别的补丁行：乱写一行"]

def test_补丁解析_全角冒号与空行():
    ps, bad = S.parse_patches("\n改 S2：新乙。\n\n")
    assert ps == [S.Patch("改", 2, "新乙。")] and bad == []

def test_只改点名句_其余一字不变():
    a = S.apply("甲。乙。丙。", [S.Patch("改", 2, "新乙。")], named={2}, allow_append=False)
    assert a.text == "甲。新乙。丙。" and a.rejected == [] and a.touched == {2}

def test_改未点名的句子被拒():
    a = S.apply("甲。乙。", [S.Patch("改", 1, "新甲。")], named={2}, allow_append=False)
    assert a.text == "甲。乙。" and "S1 未被点名" in a.rejected[0]

def test_越界句号被拒():
    a = S.apply("甲。", [S.Patch("删", 9)], named={9}, allow_append=False)
    assert a.text == "甲。" and "S9 不存在" in a.rejected[0]

def test_增末尾需要新增许可():
    assert S.apply("甲。", [S.Patch("增", None, "尾。")], named=set(), allow_append=False).rejected
    assert S.apply("甲。", [S.Patch("增", None, "尾。")], named=set(), allow_append=True).text == "甲。尾。"

def test_同句多次以最后一条为准_改出两句按两句():
    a = S.apply("甲。乙。", [S.Patch("改", 2, "错。"), S.Patch("改", 2, "新一。新二。")], named={2}, allow_append=False)
    assert _texts(a.text) == ["甲。", "新一。", "新二。"] and a.old_to_new[2] == [2, 3]

def test_删除后重新编号():
    a = S.apply("甲。乙。丙。", [S.Patch("删", 2)], named={2}, allow_append=False)
    assert a.text == "甲。丙。" and a.old_to_new == {1: [1], 2: [], 3: [2]}

def test_增在某句后_保留换行():
    a = S.apply("甲。\n乙。\n", [S.Patch("增", 1, "插。")], named={1}, allow_append=False)
    assert a.text == "甲。\n插。\n乙。\n" and a.old_to_new == {1: [1], 2: [3]}

def test_片段定位():
    assert S.locate("毛利率上升。份额扩大。", "「份额扩大」") == [2]
    assert S.locate("毛利率上升。", "完全无关") == []

def test_改前改后对照():
    old = "甲。乙。丙。"
    a = S.apply(old, [S.Patch("改", 2, "新乙。"), S.Patch("删", 3)], named={2, 3}, allow_append=False)
    out = S.before_after(old, a)
    assert "改前" in out and "改后" in out
    assert "乙。" in out and "新乙。" in out
    assert "S3→" in out and "S1→S1" in out
