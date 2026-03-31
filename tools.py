import httpx
import asyncio
from ssh_manager import ssh_manager
from config import settings
import json
import logging
import re

logger = logging.getLogger(__name__)

# Security constraints
ALLOWED_NAMESPACES = {"weixu", "default", "kube-system", "gpu-operator"}
ALLOWED_SERVICES = {"api-proxy", "codex-proxy"}
DEPLOY_NAME_RE = re.compile(r'^[a-z0-9][a-z0-9\-]{0,62}$')


class ToolExecutionError(Exception):
    """Tool execution failed"""
    pass


# ============================================================================
# DIAGNOSTIC TOOLS (Read-only)
# ============================================================================

async def check_litellm_health() -> dict:
    """Check LiteLLM router health - tries /health first, falls back to /v1/models"""
    result = {}
    try:
        # verify=False: LiteLLM router uses an internal cert on router.ai.iiis.co:9443.
        # This is an internal infrastructure call; TLS provides transport encryption
        # but the certificate is not publicly CA-signed. (#4)
        async with httpx.AsyncClient(timeout=15.0, verify=False) as client:
            headers = {"Authorization": f"Bearer {settings.litellm_master_key}"}
            # Try /health first
            try:
                resp = await client.get(f"{settings.litellm_proxy_url}/health", headers=headers)
                result["health_endpoint"] = {
                    "status": "ok" if resp.status_code == 200 else "error",
                    "status_code": resp.status_code,
                    "response": resp.text[:300]
                }
            except Exception as e:
                result["health_endpoint"] = {"status": "timeout", "error": str(e)[:200]}

            # Also check /v1/models as backup indicator
            try:
                resp2 = await client.get(f"{settings.litellm_proxy_url}/v1/models", headers=headers)
                result["models_endpoint"] = {
                    "status": "ok" if resp2.status_code == 200 else "error",
                    "status_code": resp2.status_code,
                    "model_count": len(resp2.json().get("data", [])) if resp2.status_code == 200 else 0
                }
            except Exception as e:
                result["models_endpoint"] = {"status": "error", "error": str(e)[:200]}

            # Overall status: ok if either endpoint works
            health_ok = result.get("health_endpoint", {}).get("status") == "ok"
            models_ok = result.get("models_endpoint", {}).get("status") == "ok"
            result["status"] = "ok" if (health_ok or models_ok) else "error"
            if not health_ok and models_ok:
                result["note"] = "/health 超时但 /v1/models 正常，LiteLLM 可能负载较高但仍在服务"

            return result
    except Exception as e:
        return {"status": "error", "error": str(e)}


async def check_litellm_models() -> dict:
    """List available models from LiteLLM"""
    try:
        # verify=False: internal LiteLLM endpoint with self-signed cert (#4)
        async with httpx.AsyncClient(timeout=10.0, verify=False) as client:
            resp = await client.get(
                f"{settings.litellm_proxy_url}/v1/models",
                headers={"Authorization": f"Bearer {settings.litellm_master_key}"}
            )
            if resp.status_code == 200:
                data = resp.json()
                models = [m['id'] for m in data.get('data', [])]
                return {"status": "ok", "model_count": len(models), "models": models[:10]}
            else:
                return {"status": "error", "status_code": resp.status_code}
    except Exception as e:
        return {"status": "error", "error": str(e)}


async def test_model_call(model: str = "iiis/aws/claude-sonnet-4-5-20250929") -> dict:
    """Test calling a model via LiteLLM"""
    try:
        async with httpx.AsyncClient(timeout=30.0, verify=False) as client:
            resp = await client.post(
                f"{settings.litellm_proxy_url}/v1/chat/completions",
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": "Hi"}],
                    "max_tokens": 10
                },
                headers={"Authorization": f"Bearer {settings.litellm_master_key}"}
            )
            if resp.status_code == 200:
                data = resp.json()
                return {
                    "status": "ok",
                    "model": data.get("model"),
                    "response": data.get("choices", [{}])[0].get("message", {}).get("content", "")
                }
            else:
                return {
                    "status": "error",
                    "status_code": resp.status_code,
                    "response": resp.text[:500]
                }
    except Exception as e:
        return {"status": "error", "error": str(e)}


async def check_proxy_health() -> dict:
    """Check AWS proxy services health"""
    results = {}
    
    # Check Anthropic proxy
    try:
        async with httpx.AsyncClient(timeout=10.0, verify=False) as client:
            resp = await client.get("https://p0.ai.iiis.co:9443/health")
            results["anthropic_proxy"] = {
                "status": "ok" if resp.status_code == 200 else "error",
                "status_code": resp.status_code
            }
    except Exception as e:
        results["anthropic_proxy"] = {"status": "error", "error": str(e)}
    
    # Check Codex proxy
    try:
        async with httpx.AsyncClient(timeout=10.0, verify=False) as client:
            resp = await client.get("https://p0.ai.iiis.co:9444/health")
            results["codex_proxy"] = {
                "status": "ok" if resp.status_code == 200 else "error",
                "status_code": resp.status_code
            }
    except Exception as e:
        results["codex_proxy"] = {"status": "error", "error": str(e)}
    
    return results


async def check_proxy_cert() -> dict:
    """Check TLS certificate validity"""
    # This would require openssl or Python ssl module to check cert expiry
    # Simplified version: just try HTTPS connection
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:  # verify=True
            resp = await client.get("https://p0.ai.iiis.co:9443/health")
            return {"status": "ok", "message": "Certificate valid"}
    except httpx.ConnectError as e:
        if "certificate" in str(e).lower():
            return {"status": "error", "error": "Certificate issue", "detail": str(e)}
        return {"status": "error", "error": str(e)}
    except Exception as e:
        return {"status": "error", "error": str(e)}


async def check_k8s_nodes() -> dict:
    """Check K8s cluster nodes status"""
    stdout, stderr, code = await ssh_manager.run_kubectl("get nodes -o json")
    
    if code != 0:
        return {"status": "error", "error": stderr}
    
    try:
        data = json.loads(stdout)
        nodes = data.get("items", [])
        
        results = {
            "total": len(nodes),
            "ready": 0,
            "not_ready": [],
        }
        
        for node in nodes:
            name = node["metadata"]["name"]
            conditions = node.get("status", {}).get("conditions", [])
            ready = any(c["type"] == "Ready" and c["status"] == "True" for c in conditions)
            
            if ready:
                results["ready"] += 1
            else:
                results["not_ready"].append(name)
        
        return {"status": "ok", **results}
    except Exception as e:
        return {"status": "error", "error": f"Parse error: {e}"}


async def check_k8s_pods(namespace: str = "weixu") -> dict:
    """Check pods in a namespace"""
    if namespace not in ALLOWED_NAMESPACES:
        return {"status": "error", "error": f"Namespace {namespace} not allowed"}
    
    stdout, stderr, code = await ssh_manager.run_kubectl(f"get pods -n {namespace} -o json")
    
    if code != 0:
        return {"status": "error", "error": stderr}
    
    try:
        data = json.loads(stdout)
        pods = data.get("items", [])
        
        results = {
            "total": len(pods),
            "running": [],
            "failed": [],
            "pending": [],
            "other": []
        }
        
        for pod in pods:
            name = pod["metadata"]["name"]
            phase = pod.get("status", {}).get("phase", "Unknown")
            restarts = sum(
                cs.get("restartCount", 0)
                for cs in pod.get("status", {}).get("containerStatuses", [])
            )
            info = f"{name} ({phase}, restarts={restarts})"
            
            if phase == "Running":
                results["running"].append(info)
            elif phase == "Failed":
                results["failed"].append(info)
            elif phase == "Pending":
                results["pending"].append(info)
            else:
                results["other"].append(info)
        
        return {
            "status": "ok",
            "total": len(pods),
            "running_count": len(results["running"]),
            "failed_count": len(results["failed"]),
            "pending_count": len(results["pending"]),
            "pods": results
        }
    except Exception as e:
        return {"status": "error", "error": f"Parse error: {e}"}


async def check_k8s_pod_logs(namespace: str, pod_name: str, tail: int = 50) -> dict:
    """Get recent logs from a pod"""
    if namespace not in ALLOWED_NAMESPACES:
        return {"status": "error", "error": f"Namespace {namespace} not allowed"}
    
    if not DEPLOY_NAME_RE.match(pod_name):
        return {"status": "error", "error": "Invalid pod name"}
    
    stdout, stderr, code = await ssh_manager.run_kubectl(
        f"logs -n {namespace} {pod_name} --tail={tail}"
    )
    
    if code != 0:
        return {"status": "error", "error": stderr}
    
    return {"status": "ok", "logs": stdout[-2000:]}  # Truncate to 2KB


async def check_network(target: str) -> dict:
    """Test network connectivity to a target"""
    # Simple HTTP check
    if not target.startswith("http"):
        target = f"https://{target}"
    
    try:
        async with httpx.AsyncClient(timeout=10.0, verify=False) as client:
            resp = await client.get(target)
            return {"status": "ok", "status_code": resp.status_code}
    except Exception as e:
        return {"status": "error", "error": str(e)}


# ============================================================================
# REPAIR TOOLS (With side effects - use carefully)
# ============================================================================

async def check_proxy_logs(service_name: str, tail: int = 100, grep: str = "") -> dict:
    """Check proxy service logs via journalctl"""
    if service_name not in ALLOWED_SERVICES:
        return {"status": "error", "error": f"Service {service_name} not allowed"}
    
    cmd = f"journalctl -u {service_name} --no-pager -n {min(tail, 500)}"
    if grep:
        # Sanitize grep pattern
        safe_grep = grep.replace("'", "").replace(";", "").replace("|", "").replace("&", "")[:100]
        cmd += f" | grep -i '{safe_grep}'"
    
    proc = await asyncio.create_subprocess_shell(
        cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE
    )
    
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=15)
        output = stdout.decode()[-4000:]  # Truncate to 4KB
        return {"status": "ok", "logs": output, "lines": output.count('\n')}
    except asyncio.TimeoutError:
        proc.kill()
        return {"status": "error", "error": "Timeout"}


async def check_proxy_token_status() -> dict:
    """Check Codex proxy token pool status"""
    try:
        async with httpx.AsyncClient(timeout=10.0, verify=False) as client:
            resp = await client.get(
                "http://localhost:8089/v1/token-status",
                headers={"X-API-Key": settings.anthropic_api_key}
            )
            if resp.status_code == 200:
                return {"status": "ok", "data": resp.json()}
            else:
                return {"status": "error", "status_code": resp.status_code, "response": resp.text[:500]}
    except Exception as e:
        return {"status": "error", "error": str(e)}


async def describe_k8s_pod(namespace: str, pod_name: str) -> dict:
    """Describe a pod to see events and conditions"""
    if namespace not in ALLOWED_NAMESPACES:
        return {"status": "error", "error": f"Namespace {namespace} not allowed"}
    
    if not DEPLOY_NAME_RE.match(pod_name.split('-')[0]):
        return {"status": "error", "error": "Invalid pod name"}
    
    stdout, stderr, code = await ssh_manager.run_kubectl(
        f"describe pod -n {namespace} {pod_name}"
    )
    
    if code != 0:
        return {"status": "error", "error": stderr}
    
    # Truncate but keep Events section (usually at the end)
    output = stdout[-4000:]
    return {"status": "ok", "output": output}


async def check_k8s_deployment(namespace: str, deployment_name: str = "") -> dict:
    """Check deployment status (replicas, available, conditions)"""
    if namespace not in ALLOWED_NAMESPACES:
        return {"status": "error", "error": f"Namespace {namespace} not allowed"}
    
    target = f"deployment/{deployment_name}" if deployment_name else "deployments"
    stdout, stderr, code = await ssh_manager.run_kubectl(
        f"get {target} -n {namespace} -o json"
    )
    
    if code != 0:
        return {"status": "error", "error": stderr}
    
    try:
        data = json.loads(stdout)
        items = data.get("items", [data]) if "items" in data else [data]
        
        results = []
        for item in items:
            name = item["metadata"]["name"]
            spec = item.get("spec", {})
            status = item.get("status", {})
            results.append({
                "name": name,
                "replicas": spec.get("replicas", 0),
                "ready": status.get("readyReplicas", 0),
                "available": status.get("availableReplicas", 0),
                "unavailable": status.get("unavailableReplicas", 0),
            })
        
        return {"status": "ok", "deployments": results}
    except Exception as e:
        return {"status": "error", "error": f"Parse error: {e}"}


async def run_kubectl_readonly(command: str) -> dict:
    """Run a read-only kubectl command (get, describe, top, logs only).
    #5: Delegates to ssh_manager.run_kubectl_readonly which validates the
    subcommand against a whitelist and uses shell=False to prevent injection.
    """
    command = command.strip()
    # #5: Block dangerous flags regardless (defense in depth)
    dangerous = ["--force", "--grace-period=0", "delete", "exec", "apply", "patch", "edit"]
    if any(d in command for d in dangerous):
        return {"status": "error", "error": "Dangerous flags/subcommands not allowed"}
    
    # #5: Use validated method that checks first arg against whitelist
    stdout, stderr, code = await ssh_manager.run_kubectl_readonly(command)
    
    if code != 0:
        return {"status": "error", "error": stderr[:2000]}
    
    return {"status": "ok", "output": stdout[-4000:]}


async def check_host_resources() -> dict:
    """Check AWS host CPU, memory, disk usage"""
    cmd = """echo '=== MEMORY ===' && free -h && echo '=== DISK ===' && df -h / /tmp && echo '=== LOAD ===' && uptime && echo '=== TOP PROCESSES ===' && ps aux --sort=-%mem | head -10"""
    proc = await asyncio.create_subprocess_shell(
        cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=10)
        return {"status": "ok", "output": stdout.decode()[-3000:]}
    except asyncio.TimeoutError:
        proc.kill()
        return {"status": "error", "error": "Timeout"}


async def check_service_status(service_name: str) -> dict:
    """Check systemd service status (active, uptime, recent exit code)"""
    if service_name not in ALLOWED_SERVICES | {"oncall-agent"}:
        return {"status": "error", "error": f"Service {service_name} not allowed"}

    cmd = f"systemctl status {service_name} --no-pager -l"
    proc = await asyncio.create_subprocess_shell(
        cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=10)
        output = stdout.decode()
        # Parse key fields
        is_active = "active (running)" in output
        return {
            "status": "ok",
            "active": is_active,
            "output": output[-2000:]
        }
    except asyncio.TimeoutError:
        proc.kill()
        return {"status": "error", "error": "Timeout"}


async def check_litellm_config(model_name: str = "") -> dict:
    """Query LiteLLM model config (api_base, params, etc.)"""
    try:
        async with httpx.AsyncClient(timeout=10.0, verify=False) as client:
            if model_name:
                # Get specific model info
                resp = await client.get(
                    f"{settings.litellm_proxy_url}/model/info",
                    headers={"Authorization": f"Bearer {settings.litellm_master_key}"}
                )
            else:
                resp = await client.get(
                    f"{settings.litellm_proxy_url}/model/info",
                    headers={"Authorization": f"Bearer {settings.litellm_master_key}"}
                )

            if resp.status_code == 200:
                data = resp.json()
                models = data.get("data", [])
                if model_name:
                    # Filter to matching model
                    matches = [m for m in models if model_name in m.get("model_name", "")]
                    return {"status": "ok", "models": matches[:5]}
                else:
                    # Summary of all models
                    summary = [{"name": m.get("model_name"), "provider": m.get("litellm_params", {}).get("model", "")} for m in models]
                    return {"status": "ok", "total": len(summary), "models": summary[:30]}
            else:
                return {"status": "error", "status_code": resp.status_code, "response": resp.text[:500]}
    except Exception as e:
        return {"status": "error", "error": str(e)}


async def check_k8s_events(namespace: str, minutes: int = 30) -> dict:
    """Get recent K8s events in a namespace (scheduling failures, OOM, image pull errors)"""
    if namespace not in ALLOWED_NAMESPACES:
        return {"status": "error", "error": f"Namespace {namespace} not allowed"}

    stdout, stderr, code = await ssh_manager.run_kubectl(
        f"get events -n {namespace} --sort-by=.lastTimestamp"
    )

    if code != 0:
        return {"status": "error", "error": stderr}

    # Return last portion (most recent events are at the bottom)
    return {"status": "ok", "events": stdout[-4000:]}


async def check_k8s_services(namespace: str, service_name: str = "") -> dict:
    """Check K8s service endpoints (are pods behind the service healthy?)"""
    if namespace not in ALLOWED_NAMESPACES:
        return {"status": "error", "error": f"Namespace {namespace} not allowed"}

    target = f"endpoints/{service_name}" if service_name else "endpoints"
    stdout, stderr, code = await ssh_manager.run_kubectl(
        f"get {target} -n {namespace} -o json"
    )

    if code != 0:
        return {"status": "error", "error": stderr}

    try:
        data = json.loads(stdout)
        items = data.get("items", [data]) if "items" in data else [data]

        results = []
        for item in items:
            name = item["metadata"]["name"]
            subsets = item.get("subsets", [])
            addresses = []
            not_ready = []
            for subset in subsets:
                addresses.extend([a.get("ip") for a in subset.get("addresses", [])])
                not_ready.extend([a.get("ip") for a in subset.get("notReadyAddresses", [])])
            results.append({
                "name": name,
                "ready_endpoints": len(addresses),
                "not_ready_endpoints": len(not_ready),
                "addresses": addresses[:10]
            })

        return {"status": "ok", "services": results}
    except Exception as e:
        return {"status": "error", "error": f"Parse error: {e}"}


async def scale_deployment(namespace: str, deployment_name: str, replicas: int) -> dict:
    """Scale a deployment up or down (emergency scaling)"""
    if namespace not in ALLOWED_NAMESPACES:
        return {"status": "error", "error": f"Namespace {namespace} not allowed"}

    if not DEPLOY_NAME_RE.match(deployment_name):
        return {"status": "error", "error": "Invalid deployment name"}

    if replicas < 0 or replicas > 10:
        return {"status": "error", "error": "Replicas must be 0-10"}

    stdout, stderr, code = await ssh_manager.run_kubectl(
        f"scale deployment/{deployment_name} -n {namespace} --replicas={replicas}"
    )

    if code != 0:
        return {"status": "error", "error": stderr}

    return {"status": "ok", "output": stdout}


async def send_notification(subject: str, body: str) -> dict:
    """Send email notification to admin"""
    import smtplib
    from email.mime.text import MIMEText

    try:
        msg = MIMEText(body, "plain", "utf-8")
        msg["Subject"] = f"[OnCall Agent] {subject}"
        msg["From"] = settings.smtp_from
        msg["To"] = settings.admin_email

        if settings.smtp_port == 465:
            server = smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=10)
        else:
            server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10)
            server.starttls()

        server.login(settings.smtp_user, settings.smtp_pass)
        server.send_message(msg)
        server.quit()
        return {"status": "ok", "message": f"Email sent to {settings.admin_email}"}
    except Exception as e:
        return {"status": "error", "error": str(e)}


async def run_ssh_on_node(node_name: str, command: str) -> dict:
    """Run a command on a K8s cluster node via SSH jump host (read-only commands only).
    #6: Command validation and injection prevention delegated to ssh_manager.run_ssh
    which validates first token against whitelist and uses shell=False locally.
    """
    command = command.strip()

    # #6: Block dangerous shell meta-characters as a defense-in-depth layer
    dangerous = [";", "&&", "||", "|", ">", "<", "`", "$(", "rm ", "kill", "reboot", "shutdown"]
    if any(d in command for d in dangerous):
        return {"status": "error", "error": "Dangerous characters/commands not allowed"}

    # Validate node name (n02-n57 format)
    if not re.match(r'^n\d{2,3}$', node_name):
        return {"status": "error", "error": "Invalid node name (expected n02-n57)"}

    # #6: ssh_manager.run_ssh validates command first token against whitelist
    stdout, stderr, code = await ssh_manager.run_ssh(node_name, command)

    if code != 0:
        return {"status": "error", "error": stderr[:2000]}

    return {"status": "ok", "output": stdout[-4000:]}


async def check_certificate_expiry() -> dict:
    """Check TLS certificate expiry dates for all proxy endpoints"""
    import ssl
    import socket
    from datetime import datetime

    endpoints = [
        ("p0.ai.iiis.co", 9443, "Anthropic proxy"),
        ("p0.ai.iiis.co", 9444, "Codex proxy"),
        ("p0.ai.iiis.co", 9445, "OnCall agent"),
        ("router.ai.iiis.co", 9443, "LiteLLM"),
    ]

    results = []
    for host, port, label in endpoints:
        try:
            # Use openssl via subprocess for reliable cert info
            cmd = f"echo | openssl s_client -servername {host} -connect {host}:{port} 2>/dev/null | openssl x509 -noout -dates -subject 2>/dev/null"
            proc = await asyncio.create_subprocess_shell(
                cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=10)
            output = stdout.decode().strip()

            if output:
                info = {"endpoint": f"{host}:{port}", "label": label}
                for line in output.split("\n"):
                    line = line.strip()
                    if line.startswith("notBefore="):
                        info["not_before"] = line.split("=", 1)[1]
                    elif line.startswith("notAfter="):
                        not_after_str = line.split("=", 1)[1]
                        info["not_after"] = not_after_str
                        try:
                            expiry = datetime.strptime(not_after_str, "%b %d %H:%M:%S %Y %Z")
                            info["days_left"] = (expiry - datetime.utcnow()).days
                            info["warning"] = info["days_left"] < 14
                        except ValueError:
                            pass
                    elif line.startswith("subject="):
                        info["subject"] = line.split("=", 1)[1].strip()
                results.append(info)
            else:
                results.append({"endpoint": f"{host}:{port}", "label": label, "status": "no cert info"})
        except asyncio.TimeoutError:
            results.append({"endpoint": f"{host}:{port}", "label": label, "status": "timeout"})
        except Exception as e:
            results.append({"endpoint": f"{host}:{port}", "label": label, "status": "error", "error": str(e)})

    return {"status": "ok", "certificates": results}


async def check_gpu_status() -> dict:
    """Check GPU allocation across cluster nodes"""
    stdout, stderr, code = await ssh_manager.run_kubectl(
        "get nodes -o json"
    )
    
    if code != 0:
        return {"status": "error", "error": stderr}
    
    try:
        data = json.loads(stdout)
        nodes = data.get("items", [])
        
        gpu_nodes = []
        total_gpus = 0
        allocatable_gpus = 0
        
        for node in nodes:
            name = node["metadata"]["name"]
            capacity = node.get("status", {}).get("capacity", {})
            allocatable = node.get("status", {}).get("allocatable", {})
            
            gpu_cap = int(capacity.get("nvidia.com/gpu", 0))
            gpu_alloc = int(allocatable.get("nvidia.com/gpu", 0))
            
            if gpu_cap > 0:
                total_gpus += gpu_cap
                allocatable_gpus += gpu_alloc
                
                conditions = node.get("status", {}).get("conditions", [])
                ready = any(c["type"] == "Ready" and c["status"] == "True" for c in conditions)
                
                gpu_nodes.append({
                    "name": name,
                    "gpus": gpu_cap,
                    "allocatable": gpu_alloc,
                    "ready": ready
                })
        
        return {
            "status": "ok",
            "total_gpu_nodes": len(gpu_nodes),
            "total_gpus": total_gpus,
            "allocatable_gpus": allocatable_gpus,
            "nodes": gpu_nodes[:20]  # Limit output
        }
    except Exception as e:
        return {"status": "error", "error": f"Parse error: {e}"}


async def restart_proxy_service(service_name: str) -> dict:
    """Restart a proxy service on local AWS machine"""
    if service_name not in ALLOWED_SERVICES:
        return {"status": "error", "error": f"Service {service_name} not allowed"}
    
    # Run on local machine (AWS host)
    cmd = f"sudo systemctl restart {service_name}"
    proc = await asyncio.create_subprocess_shell(
        cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE
    )
    
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=30)
        return {
            "status": "ok" if proc.returncode == 0 else "error",
            "exit_code": proc.returncode,
            "stdout": stdout.decode(),
            "stderr": stderr.decode()
        }
    except asyncio.TimeoutError:
        proc.kill()
        return {"status": "error", "error": "Timeout"}


async def restart_litellm() -> dict:
    """Restart LiteLLM deployment in K8s"""
    stdout, stderr, code = await ssh_manager.run_kubectl(
        "rollout restart deployment/litellm -n weixu"
    )
    
    if code != 0:
        return {"status": "error", "error": stderr}
    
    # Wait a bit for rollout to start
    await asyncio.sleep(2)
    
    # Check rollout status
    stdout2, stderr2, code2 = await ssh_manager.run_kubectl(
        "rollout status deployment/litellm -n weixu --timeout=60s"
    )
    
    return {
        "status": "ok" if code2 == 0 else "partial",
        "restart_output": stdout,
        "rollout_status": stdout2
    }


async def restart_model_pod(namespace: str, deployment_name: str) -> dict:
    """Restart a model deployment"""
    if namespace not in ALLOWED_NAMESPACES:
        return {"status": "error", "error": f"Namespace {namespace} not allowed"}
    
    if not DEPLOY_NAME_RE.match(deployment_name):
        return {"status": "error", "error": "Invalid deployment name"}
    
    stdout, stderr, code = await ssh_manager.run_kubectl(
        f"rollout restart deployment/{deployment_name} -n {namespace}"
    )
    
    if code != 0:
        return {"status": "error", "error": stderr}
    
    return {"status": "ok", "output": stdout}


# ============================================================================
# TOOL REGISTRY (for Claude API tool definitions)
# ============================================================================

TOOL_DEFINITIONS = [
    {
        "name": "check_litellm_health",
        "description": "检查 LiteLLM router 的健康状态 (/health endpoint)",
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": []
        }
    },
    {
        "name": "check_litellm_models",
        "description": "列出 LiteLLM 可用的模型列表",
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": []
        }
    },
    {
        "name": "test_model_call",
        "description": "测试调用一个模型，发送简单的 hello 请求",
        "input_schema": {
            "type": "object",
            "properties": {
                "model": {
                    "type": "string",
                    "description": "模型名称，默认 iiis/aws/claude-sonnet-4-5-20250929"
                }
            },
            "required": []
        }
    },
    {
        "name": "check_proxy_health",
        "description": "检查 AWS 日本代理 (p0.ai.iiis.co) 的 Anthropic 和 Codex 代理状态",
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": []
        }
    },
    {
        "name": "check_proxy_cert",
        "description": "检查代理服务的 TLS 证书是否有效",
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": []
        }
    },
    {
        "name": "check_k8s_nodes",
        "description": "检查 iiis K8s 集群所有节点的 Ready 状态",
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": []
        }
    },
    {
        "name": "check_k8s_pods",
        "description": "检查指定 namespace 中 pod 的运行状态",
        "input_schema": {
            "type": "object",
            "properties": {
                "namespace": {
                    "type": "string",
                    "description": "Namespace 名称，只能是 weixu/default/kube-system/gpu-operator",
                    "enum": ["weixu", "default", "kube-system", "gpu-operator"]
                }
            },
            "required": ["namespace"]
        }
    },
    {
        "name": "check_k8s_pod_logs",
        "description": "获取指定 pod 的最近日志（默认最后 50 行）",
        "input_schema": {
            "type": "object",
            "properties": {
                "namespace": {
                    "type": "string",
                    "enum": ["weixu", "default", "kube-system", "gpu-operator"]
                },
                "pod_name": {
                    "type": "string",
                    "description": "Pod 名称"
                },
                "tail": {
                    "type": "integer",
                    "description": "显示最后 N 行，默认 50",
                    "default": 50
                }
            },
            "required": ["namespace", "pod_name"]
        }
    },
    {
        "name": "check_network",
        "description": "测试到指定目标的网络连通性 (HTTP/HTTPS)",
        "input_schema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": "目标 URL 或域名"
                }
            },
            "required": ["target"]
        }
    },
    {
        "name": "check_proxy_logs",
        "description": "查看 AWS 代理服务的 journalctl 日志，可选过滤关键词",
        "input_schema": {
            "type": "object",
            "properties": {
                "service_name": {
                    "type": "string",
                    "enum": ["api-proxy", "codex-proxy"],
                    "description": "服务名称"
                },
                "tail": {
                    "type": "integer",
                    "description": "最后 N 行日志，默认 100，最大 500",
                    "default": 100
                },
                "grep": {
                    "type": "string",
                    "description": "过滤关键词（可选），例如 'error' '429' 'timeout'"
                }
            },
            "required": ["service_name"]
        }
    },
    {
        "name": "check_proxy_token_status",
        "description": "检查 Codex proxy token 池状态（可用数、cooldown、inflight 等）",
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": []
        }
    },
    {
        "name": "describe_k8s_pod",
        "description": "kubectl describe pod，查看 Events、Conditions、容器状态等详细信息",
        "input_schema": {
            "type": "object",
            "properties": {
                "namespace": {
                    "type": "string",
                    "enum": ["weixu", "default", "kube-system", "gpu-operator"]
                },
                "pod_name": {
                    "type": "string",
                    "description": "Pod 名称"
                }
            },
            "required": ["namespace", "pod_name"]
        }
    },
    {
        "name": "check_k8s_deployment",
        "description": "检查 deployment 状态（replicas、ready、available），不指定 deployment_name 则列出所有",
        "input_schema": {
            "type": "object",
            "properties": {
                "namespace": {
                    "type": "string",
                    "enum": ["weixu", "default", "kube-system", "gpu-operator"]
                },
                "deployment_name": {
                    "type": "string",
                    "description": "Deployment 名称（可选，不填则列出全部）"
                }
            },
            "required": ["namespace"]
        }
    },
    {
        "name": "run_kubectl_readonly",
        "description": "运行只读 kubectl 命令（仅允许 get/describe/top/logs/version），用于灵活查询集群状态",
        "input_schema": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "kubectl 子命令，例如 'get events -n weixu --sort-by=.lastTimestamp' 或 'top pods -n weixu'"
                }
            },
            "required": ["command"]
        }
    },
    {
        "name": "check_gpu_status",
        "description": "检查集群 GPU 节点状态和 GPU 分配情况",
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": []
        }
    },
    {
        "name": "check_host_resources",
        "description": "检查 AWS 宿主机的 CPU、内存、磁盘使用情况和负载",
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": []
        }
    },
    {
        "name": "check_service_status",
        "description": "检查 systemd 服务状态（是否 active、运行时间、退出码）",
        "input_schema": {
            "type": "object",
            "properties": {
                "service_name": {
                    "type": "string",
                    "enum": ["api-proxy", "codex-proxy", "oncall-agent"],
                    "description": "服务名称"
                }
            },
            "required": ["service_name"]
        }
    },
    {
        "name": "check_litellm_config",
        "description": "查询 LiteLLM 模型配置信息（api_base、参数等），可指定模型名过滤",
        "input_schema": {
            "type": "object",
            "properties": {
                "model_name": {
                    "type": "string",
                    "description": "模型名称（可选，模糊匹配）"
                }
            },
            "required": []
        }
    },
    {
        "name": "check_k8s_events",
        "description": "获取 namespace 最近的 K8s Events（调度失败、OOM Kill、镜像拉取错误等）",
        "input_schema": {
            "type": "object",
            "properties": {
                "namespace": {
                    "type": "string",
                    "enum": ["weixu", "default", "kube-system", "gpu-operator"]
                },
                "minutes": {
                    "type": "integer",
                    "description": "最近 N 分钟的事件（默认 30）",
                    "default": 30
                }
            },
            "required": ["namespace"]
        }
    },
    {
        "name": "check_k8s_services",
        "description": "检查 K8s Service 的 endpoints（后端 pod 是否健康、IP 是否正确）",
        "input_schema": {
            "type": "object",
            "properties": {
                "namespace": {
                    "type": "string",
                    "enum": ["weixu", "default", "kube-system", "gpu-operator"]
                },
                "service_name": {
                    "type": "string",
                    "description": "Service 名称（可选，不填列出全部）"
                }
            },
            "required": ["namespace"]
        }
    },
    {
        "name": "scale_deployment",
        "description": "紧急扩缩容 deployment（例如 LiteLLM 负载高时扩容），replicas 范围 0-10",
        "input_schema": {
            "type": "object",
            "properties": {
                "namespace": {
                    "type": "string",
                    "enum": ["weixu", "default", "kube-system", "gpu-operator"]
                },
                "deployment_name": {
                    "type": "string",
                    "description": "Deployment 名称"
                },
                "replicas": {
                    "type": "integer",
                    "description": "目标副本数 (0-10)",
                    "minimum": 0,
                    "maximum": 10
                }
            },
            "required": ["namespace", "deployment_name", "replicas"]
        }
    },
    {
        "name": "send_notification",
        "description": "发送邮件通知给管理员（用于升级问题或重要事件告警）",
        "input_schema": {
            "type": "object",
            "properties": {
                "subject": {
                    "type": "string",
                    "description": "邮件主题"
                },
                "body": {
                    "type": "string",
                    "description": "邮件正文"
                }
            },
            "required": ["subject", "body"]
        }
    },
    {
        "name": "run_ssh_on_node",
        "description": "通过 SSH jump host 在 K8s 集群节点上执行只读命令（nvidia-smi、dmesg、free 等）",
        "input_schema": {
            "type": "object",
            "properties": {
                "node_name": {
                    "type": "string",
                    "description": "节点名称，如 n02、n36"
                },
                "command": {
                    "type": "string",
                    "description": "只读命令，允许: nvidia-smi, dmesg, uptime, free, df, cat /proc/*, ip addr, top -bn1, ps aux, lsblk"
                }
            },
            "required": ["node_name", "command"]
        }
    },
    {
        "name": "check_certificate_expiry",
        "description": "检查所有代理端点的 TLS 证书过期时间（含剩余天数和告警）",
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": []
        }
    },
    {
        "name": "restart_proxy_service",
        "description": "重启 AWS 本地的代理服务 (api-proxy 或 codex-proxy)，仅当确认服务挂掉时使用",
        "input_schema": {
            "type": "object",
            "properties": {
                "service_name": {
                    "type": "string",
                    "enum": ["api-proxy", "codex-proxy"]
                }
            },
            "required": ["service_name"]
        }
    },
    {
        "name": "restart_litellm",
        "description": "重启 LiteLLM deployment，触发零停机滚动更新",
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": []
        }
    },
    {
        "name": "restart_model_pod",
        "description": "重启指定的模型 deployment (rollout restart)",
        "input_schema": {
            "type": "object",
            "properties": {
                "namespace": {
                    "type": "string",
                    "enum": ["weixu", "default", "kube-system", "gpu-operator"]
                },
                "deployment_name": {
                    "type": "string",
                    "description": "Deployment 名称"
                }
            },
            "required": ["namespace", "deployment_name"]
        }
    }
]


# Tool dispatcher
TOOL_FUNCTIONS = {
    "check_litellm_health": check_litellm_health,
    "check_litellm_models": check_litellm_models,
    "test_model_call": test_model_call,
    "check_proxy_health": check_proxy_health,
    "check_proxy_cert": check_proxy_cert,
    "check_k8s_nodes": check_k8s_nodes,
    "check_k8s_pods": check_k8s_pods,
    "check_k8s_pod_logs": check_k8s_pod_logs,
    "check_network": check_network,
    "check_proxy_logs": check_proxy_logs,
    "check_proxy_token_status": check_proxy_token_status,
    "describe_k8s_pod": describe_k8s_pod,
    "check_k8s_deployment": check_k8s_deployment,
    "run_kubectl_readonly": run_kubectl_readonly,
    "check_gpu_status": check_gpu_status,
    "check_host_resources": check_host_resources,
    "check_service_status": check_service_status,
    "check_litellm_config": check_litellm_config,
    "check_k8s_events": check_k8s_events,
    "check_k8s_services": check_k8s_services,
    "scale_deployment": scale_deployment,
    "send_notification": send_notification,
    "run_ssh_on_node": run_ssh_on_node,
    "check_certificate_expiry": check_certificate_expiry,
    "restart_proxy_service": restart_proxy_service,
    "restart_litellm": restart_litellm,
    "restart_model_pod": restart_model_pod,
}


async def execute_tool(tool_name: str, tool_input: dict) -> dict:
    """Execute a tool by name with given input"""
    if tool_name not in TOOL_FUNCTIONS:
        return {"status": "error", "error": f"Unknown tool: {tool_name}"}
    
    try:
        func = TOOL_FUNCTIONS[tool_name]
        result = await asyncio.wait_for(
            func(**tool_input),
            timeout=settings.tool_timeout
        )
        return result
    except asyncio.TimeoutError:
        return {"status": "error", "error": "Tool execution timeout"}
    except Exception as e:
        logger.exception(f"Tool {tool_name} failed")
        return {"status": "error", "error": str(e)}
