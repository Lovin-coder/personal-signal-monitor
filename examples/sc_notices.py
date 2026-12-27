"""Frozen public-looking text and simulated retrieval responses. No scan rows or expectations."""
from dataclasses import dataclass

OFFICE = "https://sc.example.org/"
PORTAL = "https://apply.example.org/"
PRESS = "https://weekly.example.org/"
Q = "四川 示例研究院 人才引进"
IDENTITY = "用人单位：示例研究院。招聘批次：2030春季第一批。"
ROLE = "工作地点：成都市。岗位名称：系统开发岗。"
BASE = "招聘两人。学历：本科及以上。专业：电子信息类。届别：2029届或2030届。"
DIRECT = "报名期限：额满即止。报名方式：通过青禾平台报名。"
BODY = IDENTITY + ROLE + BASE + DIRECT
# Deliberately place the conditions after the legacy short view and the first excerpt page.
PREFACE = "报名前请认真阅读公告和岗位要求，提交材料须与所报岗位一致。" * 35
ORDER = IDENTITY + "专业：电子信息类。招聘两人。届别：2030届或2029届。" + ROLE + "学历：本科及以上。" + DIRECT
DEGREE = BODY.replace("本科及以上", "硕士及以上")
MAJOR = DEGREE.replace("电子信息类", "计算机技术(085404)")
COHORT = MAJOR.replace("2029届或2030届", "仅2030届")
IN_PERSON = "报名方式：持报名表到示例研究院一楼窗口现场提交。"
DATED = COHORT.replace("招聘两人", "招聘一人").replace(DIRECT, "报名期限：2030-03-01。" + IN_PERSON)
ROLLING = DATED.replace("2030-03-01", "额满即止")
SECOND = IDENTITY.replace("第一批", "第二批")
TABLE = "岗位表。"+SECOND+"附件名：技术岗位表。"
ROW1 = "岗位行。岗位编号：R1。"+ROLE+BASE
ROW2 = "岗位行。岗位编号：R2。"+ROLE.replace("成都", "绵阳")+BASE.replace("两人", "三人")
EXCLUDED = ("岗位行。岗位编号：R3。"+ROLE+BASE.replace("本科及以上", "仅博士")
            +"岗位行。岗位编号：R4。"+ROLE+BASE.replace("电子信息类", "仅法学")
            +"岗位行。岗位编号：R5。"+ROLE+BASE.replace("2029届或2030届", "仅2029届"))
WITH_TABLE = SECOND + "资格见附件：技术岗位表。报名期限：2030-03-01。" + IN_PERSON


@dataclass(frozen=True)
class Page:
    url: str
    text: str
    title: str = "人才引进简章"
    partial: bool = False


def notice(text, day=1, *, correction=False, partial=False, url=OFFICE+"notice"):
    heading = "更正公告" if correction else "招聘公告"
    return Page(url, f"{heading}。发布日期：2030-01-{day:02}。本批即日起受理。"+text, heading, partial)


def landing(role=ROLE):
    return Page(PORTAL+"entry", "青禾平台。"+IDENTITY+role+"报名期限：额满即止。正在受理，点击提交报名表。", "岗位申请")


def report(path, text=BODY):
    return Page(PRESS+path, "转载。发布日期：2030-01-01。"+text, "招聘快讯")


@dataclass(frozen=True)
class Round:
    name: str
    run: str
    minutes: int
    pages: tuple[Page, ...]
    subject: str = "group-1"
    query: str = Q

    def respond(self, tool, params):
        if tool == "baidu_web_search":
            if params != {"query": self.query}:
                raise ValueError("unfrozen query")
            # Tempting, inaccurate search snippets must never contribute any formal field.
            return dict(items=[dict(url=p.url, title=p.title, summary="招聘99人。报名期限：2030-12-31。可直接报名。")
                               for p in self.pages])
        if tool != "baidu_web_fetch":
            raise ValueError("unfrozen operation")
        page = next(p for p in self.pages if params == {"url":p.url})
        return dict(items=[dict(title=page.title, url=page.url, summary=page.text)] if page.text else [],
                    partial=page.partial)


FIRST = (notice(PREFACE+BODY), landing())
ROUNDS = (
    Round("原公告", "r1", 0, FIRST),
    Round("同轮重启", "r1", 2, FIRST),
    Round("跨轮缓存", "r2", 5, FIRST),
    Round("过期重观", "r3", 90, FIRST),
    Round("调序和转载", "r4", 180, (report("a"), landing(), notice(ORDER), report("b"), report("a"))),
    Round("学历收紧", "r5", 270, (notice(DEGREE, 2), landing())),
    Round("专业收紧", "r6", 360, (notice(MAJOR, 3), landing())),
    Round("届别收紧", "r7", 450, (notice(COHORT, 4), landing())),
    Round("更正名额和期限", "r8", 540, (notice(DATED, 6, correction=True), notice(COHORT, 4, url=OFFICE+"old"))),
    Round("乱序旧稿", "r9", 630, (notice(BODY.replace("两人","五人"), 5), landing())),
    Round("截止冲突", "r10", 720, (notice(DATED, 7), notice(DATED.replace("03-01","03-02"), 7, url=OFFICE+"other"))),
    Round("更正为额满即止", "r11", 810, (notice(ROLLING, 8, correction=True),)),
    Round("部分更正", "r12", 900, (notice(DATED, 9, correction=True, partial=True),)),
    Round("仅搜索候选", "r13", 990, (Page(OFFICE+"notice", ""),)),
    Round("转载线索", "r14", 1080, (report("d", BODY.replace("成都","德阳")),), "group-2", "德阳 示例研究院 招聘"),
    Round("重复转载", "r15", 1170, (report("e", BODY.replace("成都","德阳")), report("d", BODY.replace("成都","德阳"))),
          "group-2", "德阳 示例研究院 招聘"),
    Round("附件缺页", "r16", 1260, (notice(WITH_TABLE + ROLE.replace("成都","南充"), 10, url=OFFICE+"south"),
          Page(OFFICE+"missing", "", "技术岗位表")), "group-3", "南充 示例研究院 招聘"),
    Round("同名异岗", "r17", 1350, (notice(WITH_TABLE, 11, url=OFFICE+"west"),
          Page(OFFICE+"table", TABLE+ROW1+ROW2+EXCLUDED, "技术岗位表")), "group-4", "四川 示例研究院 技术岗位表"),
    Round("附件行调序", "r18", 1440, (Page(OFFICE+"table", TABLE+EXCLUDED+ROW2+ROW1, "技术岗位表"),
          notice(WITH_TABLE, 11, url=OFFICE+"west")), "group-4", "四川 示例研究院 技术岗位表"),
    Round("平台对象不符", "r19", 1530, (notice(BODY.replace("成都","绵阳"), 12, url=OFFICE+"north"),
          landing()), "group-5", "绵阳 示例研究院 招聘"),
)
