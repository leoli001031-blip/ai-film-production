# ai-film-production

将已明确方向的剧本、分镜与参考资产落地为可执行、可追溯的 AI 影片制作流程，覆盖锁风、空间连续、高难控点选招、提示词净稿、局部修补、声音绑定与验片交付。当用户需要规划多镜 AI 视频、解决复杂动作/跨媒介/UI/实拍合成难题、编写可提交生图或视频提示词、排查生成翻车或整理交付清单时使用；单独生图、纯转码、一般营销文案或无方向纯脑暴不使用。

## 安装

```bash
npx -y skills add leoli001031-blip/ai-film-production -g --all
```

> 若仓库设为私有，需本机已配置 GitHub 访问凭据；也可先 `git clone` 到本地后，指向本地仓库路径执行 `npx -y skills add <本地仓库路径> -g --all`。

## 使用

安装后，可以这样开始：

> 使用 $ai-film-production，先按任务车道与风险开关分诊，再读取所需参考完成制作方案、提交稿或排错交付。

## 运行依赖

- 支持 Agent Skills 的客户端
- Python 3（仅标准库，用于运行 `scripts/lint_submission.py` 路由与净稿清检脚本）

## 包含内容

- `skills/ai-film-production/SKILL.md`：R0–R5 车道与 F1–F5 风险开关路由入口、全局底线与条件工作台规则
- `skills/ai-film-production/references/`：画风空间（`scene-and-style.md`）、高难控点（`control-and-tactics.md`）、制作卡与净稿模板（`templates.md`）、声音排错与交付（`sound-and-delivery.md`）
- `skills/ai-film-production/scripts/lint_submission.py`：零外部依赖的确定性路由与提交前净稿清检脚本
- `skills/ai-film-production/agents/openai.yaml`：Agent 界面元数据

本仓库只包含运行该 Skill 所需文件，不包含本地评测样本、缓存或个人项目数据。
