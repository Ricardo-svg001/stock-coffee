#!/usr/bin/env python3
"""把 static/study/handouts/*.md 重建進 index.html 的 handout-data。

講義改完（不論是手改檔案，還是網站核准了訪客的編輯）就跑這支，頁面內嵌的
內容才會跟檔案一致。只動 handout-data 這一段，其他內嵌資料不碰。

    python3 scripts/build_study_page.py [--check]

--check 只比對不寫入；有差異時結束碼為 1，可用在 CI。
"""
import json
import sys

from study_handouts import read_all, read_page_handouts, write_page_handouts


def main(argv):
    handouts = [{k: v for k, v in h.items() if k != "seq"} for h in read_all()]
    data = {"handouts": handouts}
    current = read_page_handouts()
    same = current == data
    if "--check" in argv:
        if same:
            print("index.html 與 handouts/*.md 一致（%d 份）" % len(handouts))
            return 0
        cur = {h["id"]: h for h in current.get("handouts", [])}
        new = {h["id"]: h for h in handouts}
        for hid in sorted(set(cur) | set(new)):
            if cur.get(hid) != new.get(hid):
                print("不一致：%s" % hid)
        return 1
    write_page_handouts(data)
    print("已重建 handout-data：%d 份講義，共 %d 字" % (
        len(handouts), sum(len(h["body"]) for h in handouts)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
