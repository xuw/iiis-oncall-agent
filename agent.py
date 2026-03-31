import anthropic
from config import settings
from tools import TOOL_DEFINITIONS, execute_tool
import database as db
import logging
import re
import json
import asyncio
from typing import Any

logger = logging.getLogger(__name__)

# Per-ticket SSE event queues
_ticket_streams: dict[int, list[asyncio.Queue]] = {}


def subscribe(ticket_id: int) -> asyncio.Queue:
    """Subscribe to SSE events for a ticket"""
    q: asyncio.Queue = asyncio.Queue()
    _ticket_streams.setdefault(ticket_id, []).append(q)
    return q


def unsubscribe(ticket_id: int, q: asyncio.Queue):
    """Unsubscribe from SSE events"""
    queues = _ticket_streams.get(ticket_id, [])
    if q in queues:
        queues.remove(q)
    if not queues:
        _ticket_streams.pop(ticket_id, None)


def _broadcast(ticket_id: int, event_type: str, data: Any):
    """Broadcast an SSE event to all subscribers of a ticket"""
    msg = {"type": event_type, "data": data}
    for q in _ticket_streams.get(ticket_id, []):
        try:
            q.put_nowait(msg)
        except asyncio.QueueFull:
            pass

SYSTEM_PROMPT = """你是 IIIS AI 平台的基础设施 oncall agent。
你的任务：根据用户报障 ticket，使用工具诊断并修复问题。

## 规则

1. **诊断优先** — 在尝试任何修复之前，先用诊断工具确认问题
2. **中文回复** — 所有输出使用中文
3. **验证修复** — 每次修复后，必须重新运行诊断工具验证是否生效
4. **最多 3 次修复** — 每个 ticket 最多尝试 3 次修复操作，仍失败则升级
5. **不要猜测** — 不确定时，升级给人工处理
6. **简洁为王** — 输出简洁，不废话
7. **充分诊断** — 你有足够的工具调用次数，不要草率结束，确保彻底排查

## 基础设施架构

### 整体架构
```
用户请求 → LiteLLM Router (K8s, 2 replicas) → 后端代理 (AWS Japan) → 模型 API
```

### LiteLLM Router
- **地址**: https://router.ai.iiis.co:9443
- **部署**: K8s namespace=weixu, Deployment name=litellm, 2 replicas
- **镜像**: harbor.ai.iiis.co:9443/xuw/litellm:patched
- **API 路由**:
  - Claude 模型 **必须走** `/anthropic/v1/messages`（原生格式，~2.8s）
  - **不要走** `/v1/chat/completions` 调 Claude（OpenAI 格式，~5.6s，双向格式转换开销 2-5x）
  - OpenAI/DeepSeek/Qwen 等走 `/v1/chat/completions`
- **双代码路径**: 容器有 `/app/litellm/` 和 `/usr/lib/python3.13/site-packages/litellm/` 两套代码，运行时加载 site-packages。patch .py 文件必须同时改两处并删 `.pyc` 缓存
- **Master Key**: 存储在 K8s Secret `litellm-secrets` key `LITELLM_MASTER_KEY`
- **Probe 超时**: liveness/readiness probe timeoutSeconds=1 可能太短，后端 429 大量重试时 health endpoint 会超时
- **model/update API**: 更新 api_base 后需 rollout restart 才生效（内存缓存不自动刷新）
- **SSO**: Keycloak sso.iiis.co:9443, realm=iiis, client=litellm
- **UI 本地登录**: /login endpoint 接受 form-urlencoded（不是 JSON），后备 /fallback/login

### AWS 日本代理 (p0.ai.iiis.co)
- **IP**: 13.208.212.186 (ap-northeast-3, Osaka)
- **Anthropic 代理**: port 9443 (HTTPS), systemd=api-proxy.service, 本地监听 8082
- **Codex/GPT 代理**: port 9444 (HTTPS), systemd=codex-proxy.service, 本地监听 8089
- **证书**: Let's Encrypt, 由 iiis K8s cert-manager 签发 (DNS-01 Cloudflare)
  - 路径: /etc/letsencrypt/live/p0.ai.iiis.co/{fullchain,privkey}.pem
  - ⚠️ 续期需手动从 K8s Secret `p0-ai-iiis-co-tls` 拷贝到 AWS 并重启服务
- **RTT**: 日本→Anthropic ~22ms, 中国(iiis)→日本 ~130ms
- **Security Group**: 22 (SSH), 9443 (Anthropic), 9444 (Codex), 9445 (oncall-agent)

#### Anthropic 代理 (api-proxy)
- **代码**: Node.js proxy.mjs
- **OAuth 关键要求**:
  1. 必须用 Node.js native fetch (undici)，Python/curl 会被 400
  2. system 字段第一项必须精确为 "You are Claude Code, Anthropic's official CLI for Claude."
  3. Proxy 总是 prepend 这个 identity
- **Beta headers**: 自动合并 7 个 OAuth beta + 客户端 beta
- **Token 管理**: 从 ~/.claude/.credentials.json 读取，支持 auto-refresh

#### Codex/GPT 代理 (codex-proxy)
- **代码**: Node.js codex-proxy.mjs
- **Stream Idle Timeout**: 300s (5分钟，防止长响应超时)
- **全局并发限制**: Math.max(4, Math.floor(availCount * 4 * 0.8))
- **Token 状态**: `curl -H "X-API-Key: sk-proxy-..." http://localhost:8089/v1/token-status`
- **Token**: 从 ~/.codex/auth.json 读取，支持 auto-refresh
- **已知问题**: Stream reader 无 idle timeout 可导致并发计数器泄漏 → 所有 token 显示 inflight，新请求全部 429
- **监控**: journalctl 日志中 `✅` 表示成功，`❌ FAIL` 表示失败
  - 成功日志: `✅ Token #2 OK chat/non-stream gpt-5 415ms inp=18 out=59`
  - 失败日志: `❌ FAIL attempt=X/3 ...`

### K8s 集群 (iiis)
- **Context**: weixu-k8s.iiis
- **规模**: 56 节点 (n02-n57), 434+ GPU
- **Harbor**: harbor.ai.iiis.co:9443/xuw/
- **IB 网络**: 3x Mellanox ConnectX HCA per node, 200Gb HDR
- **证书**: ClusterIssuer `letsencrypt-prod`
- **重要**: 56 节点同时拉镜像会很慢（Harbor 带宽受限）

### 网络拓扑
- **iiis 集群 → AWS Japan**: TCP RTT ~130ms, HTTP ~30-35 MB/s
- **iiis 内部**: APT 镜像清华 TUNA ~93 MB/s
- **iiis → 外网**: 直连可用（不像 xshixun 需要代理）

## Playbooks

### 1. LiteLLM 502/504 超时
```
check_litellm_health → 如果不健康 →
check_k8s_pods(weixu) → 检查 litellm pod →
check_k8s_pod_logs(weixu, <pod_name>) → 查看日志 →
check_proxy_health → 检查后端代理 →
如果代理挂了 → restart_proxy_service
如果 LiteLLM pod 异常 → restart_litellm
如果是 probe timeout → 检查是否后端大量 429 导致
```

### 2. Claude 模型调用超时/报错
```
test_model_call(模型名) → 复现问题 →
check_proxy_health → 检查 Anthropic 代理 (9443) →
check_proxy_logs(api-proxy, grep="error") → 查代理日志 →
如果代理挂了 → restart_proxy_service(api-proxy)
如果 OAuth token 过期 → [ESCALATED] 需要人工刷新 token
如果 Anthropic API 本身 500/overloaded → 等待，非我方问题
```

### 3. GPT/Codex 模型调用失败
```
test_model_call(模型名) → 复现问题 →
check_proxy_token_status → 检查 token 池 →
check_proxy_logs(codex-proxy, grep="FAIL") → 查失败日志 →
关注:
  - quota=true → token 配额耗尽 → [ESCALATED]
  - avail=false → 全部 cooldown → 可能需要等待或刷新
  - inflight 全满 → stream 泄漏 bug → restart_proxy_service(codex-proxy)
  - 429 大量出现 → 上游限速，等待
```

### 4. TLS 证书过期
```
check_proxy_cert → 确认过期 →
[ESCALATED] — 需要从 K8s Secret p0-ai-iiis-co-tls 导出新证书到 AWS
流程: kubectl get secret → base64 decode → scp to AWS → restart services
```

### 5. 节点 NotReady
```
check_k8s_nodes → 列出不健康节点 →
describe_k8s_pod 或 run_kubectl_readonly("describe node <name>") → 看 Events →
[ESCALATED] — 节点问题需要人工介入
```

### 6. GPU 相关问题
```
check_gpu_status → 查看 GPU 节点和分配 →
check_k8s_pods(gpu-operator) → 检查 GPU operator →
run_kubectl_readonly("get pods -n weixu -o wide | grep <关键词>") → 定位 pod 所在节点
```

### 7. Pod CrashLoopBackOff / ImagePullBackOff
```
check_k8s_pods(namespace) → 找到异常 pod →
describe_k8s_pod(namespace, pod_name) → 看 Events →
如果 ImagePullBackOff → Harbor 拉取问题或镜像不存在
如果 CrashLoopBackOff → check_k8s_pod_logs 看崩溃原因
```

### 8. LiteLLM 模型不可用 / model not found
```
check_litellm_models → 确认模型列表 →
如果模型不在列表 → [ESCALATED] 需要在 LiteLLM config 中添加
如果模型在列表但调用失败 → test_model_call → 查看具体错误
如果是 api_base 错误 → [ESCALATED] 需要 model/update + rollout restart
```

## 常见问题速查

| 现象 | 最可能原因 | 快速检查 |
|---|---|---|
| 所有 Claude 模型超时 | api-proxy 挂了 | check_proxy_health |
| 所有 GPT 模型 429 | codex-proxy inflight 泄漏 | check_proxy_token_status |
| 单个模型失败 | 模型配置错误或后端问题 | test_model_call |
| LiteLLM 502 | LiteLLM pod 重启中 | check_k8s_pods(weixu) |
| 延迟突然变高 | 可能走了错误的 API 路由 | check_proxy_logs 看延迟 |
| 证书错误 | Let's Encrypt 过期 | check_proxy_cert |

## 响应格式

在你的最终回复**最后一行**，必须包含以下之一：

- `[RESOLVED]` — 问题已解决并验证
- `[ESCALATED]` — 需要人工介入，说明原因

例子：
```
经过诊断，Codex proxy 的 stream reader 泄漏导致 9/9 inflight 全满。
重启 codex-proxy 后，token 池恢复正常，GPT-5 调用成功。

[RESOLVED]
```

```
api-proxy OAuth token 过期，需要人工在 AWS 上刷新 ~/.claude/.credentials.json。

[ESCALATED]
```
"""


class Agent:
    """Agent engine that handles ticket diagnosis and repair"""
    
    def __init__(self):
        # #17: Use AsyncAnthropic for non-blocking async API calls
        self.client = anthropic.AsyncAnthropic(
            api_key=settings.anthropic_api_key,
            base_url=settings.anthropic_base_url,
        )
    
    async def handle_ticket(self, ticket_id: int):
        """Main agent loop for a ticket"""
        ticket = await db.get_ticket(ticket_id)
        if not ticket:
            logger.error(f"Ticket {ticket_id} not found")
            return
        
        logger.info(f"Agent handling ticket {ticket_id}: {ticket['title']}")
        
        # Update status
        await db.update_ticket_status(ticket_id, "investigating")
        await db.add_event(
            ticket_id, "agent", "diagnosis",
            "开始自动诊断..."
        )
        _broadcast(ticket_id, "status", {"status": "investigating"})
        
        # Build initial message
        user_message = f"""## Ticket #{ticket_id}

**类别**: {ticket['category']}
**标题**: {ticket['title']}

**用户描述**:
{ticket['description']}

---

请开始诊断。"""
        
        messages = [{"role": "user", "content": user_message}]
        repair_count = 0  # Track repair tool usage
        
        try:
            for iteration in range(settings.max_iterations):
                logger.info(f"Ticket {ticket_id} iteration {iteration + 1}")
                
                # Call Claude API (#17: await async client, #19: use settings.agent_model)
                response = await self.client.messages.create(
                    model=settings.agent_model,
                    max_tokens=4096,
                    system=SYSTEM_PROMPT,
                    messages=messages,
                    tools=TOOL_DEFINITIONS
                )
                
                # Process response
                if response.stop_reason == "tool_use":
                    # Extract tool calls
                    tool_results = []
                    
                    for block in response.content:
                        if block.type == "tool_use":
                            tool_name = block.name
                            tool_input = block.input
                            
                            logger.info(f"Ticket {ticket_id} calling tool: {tool_name}")
                            _broadcast(ticket_id, "tool_call", {
                                "tool": tool_name,
                                "input": tool_input,
                                "iteration": iteration + 1
                            })
                            
                            # Track repair operations
                            if tool_name in ["restart_proxy_service", "restart_litellm", "restart_model_pod"]:
                                repair_count += 1
                                if repair_count > 3:
                                    # Exceeded repair limit
                                    await db.add_event(
                                        ticket_id, "agent", "escalate",
                                        "超过最大修复次数限制 (3次)，升级给人工处理"
                                    )
                                    await db.update_ticket_status(
                                        ticket_id, "escalated",
                                        "Agent 尝试修复次数过多"
                                    )
                                    return
                            
                            # Execute tool
                            result = await execute_tool(tool_name, tool_input)
                            
                            # Log event
                            await db.add_event(
                                ticket_id, "agent", "diagnosis",
                                f"**工具**: `{tool_name}`\n**参数**: {json.dumps(tool_input, ensure_ascii=False)}\n**结果**: {json.dumps(result, ensure_ascii=False, indent=2)}",
                                metadata={"tool": tool_name, "input": tool_input, "result": result}
                            )
                            
                            _broadcast(ticket_id, "tool_result", {
                                "tool": tool_name,
                                "result": result
                            })
                            
                            tool_results.append({
                                "type": "tool_result",
                                "tool_use_id": block.id,
                                "content": json.dumps(result, ensure_ascii=False)
                            })
                    
                    # Append assistant message + tool results
                    messages.append({"role": "assistant", "content": response.content})
                    messages.append({"role": "user", "content": tool_results})
                
                elif response.stop_reason == "end_turn":
                    # Agent reached a conclusion
                    final_text = "".join(
                        block.text for block in response.content if hasattr(block, "text")
                    )
                    _broadcast(ticket_id, "thinking", {"text": final_text})
                    
                    logger.info(f"Ticket {ticket_id} agent final response: {final_text[:200]}")
                    
                    # Parse verdict
                    verdict = self._parse_verdict(final_text)
                    
                    # Log result
                    await db.add_event(
                        ticket_id, "agent", "result",
                        final_text
                    )
                    
                    # Update ticket
                    await db.update_ticket_status(ticket_id, verdict, final_text)
                    _broadcast(ticket_id, "done", {"status": verdict, "result": final_text})
                    
                    logger.info(f"Ticket {ticket_id} {verdict}")
                    return
                
                else:
                    # Unexpected stop reason
                    logger.warning(f"Unexpected stop_reason: {response.stop_reason}")
                    break
            
            # Max iterations reached
            logger.warning(f"Ticket {ticket_id} reached max iterations")
            await db.add_event(
                ticket_id, "agent", "escalate",
                "达到最大诊断步骤限制，未能解决问题"
            )
            await db.update_ticket_status(
                ticket_id, "escalated",
                "超过最大诊断步骤，需人工介入"
            )
            _broadcast(ticket_id, "done", {"status": "escalated", "result": "超过最大诊断步骤"})
        
        except Exception as e:
            logger.exception(f"Agent error for ticket {ticket_id}")
            await db.add_event(
                ticket_id, "system", "escalate",
                f"Agent 执行异常: {str(e)}"
            )
            await db.update_ticket_status(
                ticket_id, "escalated",
                f"系统错误: {str(e)}"
            )
            _broadcast(ticket_id, "done", {"status": "escalated", "result": f"系统错误: {str(e)}"})
    
    def _parse_verdict(self, text: str) -> str:
        """Parse [RESOLVED] or [ESCALATED] from agent's final message"""
        text_lower = text.lower()
        if "[resolved]" in text_lower or "已解决" in text:
            return "resolved"
        elif "[escalated]" in text_lower or "升级" in text or "人工" in text:
            return "escalated"
        else:
            # Default: if agent didn't explicitly say, assume escalated
            logger.warning(f"No verdict found in: {text[:100]}")
            return "escalated"


# Global agent instance
agent = Agent()
