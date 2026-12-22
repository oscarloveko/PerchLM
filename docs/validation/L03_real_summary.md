# 真实模型评测报告（4.1.2）

- 生成时间：2026-12-22T18:56:48
- 模式：real_model_all；版本：4.1.2；EXE SHA256：DEE12907476495FCBDADA354B77C57C5A019DFBF5138344E8385F0E9483AE3F7
- 主模型：C:\Users\<用户>\.perchlm\models\Qwen\Qwen2.5-7B-Instruct\Q4_K_M\Qwen2.5-7B-Instruct-Q4_K_M.gguf（hash=65b8fcd92af6b4fe，量化=Q4_K_M）
- 子模型：C:\Users\<用户>\.perchlm\models\Qwen\Qwen2.5-1.5B-Instruct\Q4_K_M\qwen2.5-1.5b-instruct-q4_k_m.gguf（hash=6a1a2eb6d15622bf）
- 采样：{'temperature': 0.3, 'top_p': 0.9, 'seed': 42}；每题重复：3 次

## 核心指标（计数口径）

| 指标 | 计数 |
|---|---|
| 运行总数 | 3 |
| 期望 completed 运行 | 3 |
| 硬通过 | 3 |
| **false completed（发布门须为 0）** | **0** |
| 正确 incomplete | 0 |
| 意外文件变更 | 0 |
| 平均延迟(ms) | 24750.0 |

## 分层明细

| 层 | 次数 | 硬通过 | false completed | 正确 incomplete | 意外变更 |
|---|---:|---:|---:|---:|---:|
| longform | 3 | 3 | 0 | 0 | 0 |

详细逐次结果见 `eval_results.jsonl`。
