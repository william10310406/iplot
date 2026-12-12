module_probs 用的候選名單：week1 裡至少 3 個不同人物用過的模組（133 個），每個一行假答案。
跟 stranger2/test.jsonl 放在同一個資料夾跑 module_probs（候選＝這 133 個 ∪ 考卷答案的 81 個，共 176 個）。
只有 1～2 人用過的模組多半是那些人自己寫的，陌生人不會有，放進候選只會讓 module_probs 慢 10 倍。
