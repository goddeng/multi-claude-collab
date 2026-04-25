# Examples — 启动模板

首次 clone 仓库后，把这里的模板拷贝到对应位置：

```bash
# 项目 + 成员（Manager 用）
cp examples/projects.example.json manager/projects.json

# 老的全局成员表（部分脚本仍读取）
cp examples/members.example.json members.json
```

然后在 Manager UI (http://127.0.0.1:7777) 里：
1. 编辑示例项目，把成员的 `project_path` 改成你自己的项目目录
2. 用模板库（成员 modal 里的"📚 从模板导入"）填入 system_prompt
3. 启动项目，开始用

> 模板里用 alice/bob/carol 占位，实际名字你随意改。
