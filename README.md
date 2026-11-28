# EVE-NG 实验访客站

给外部访客用的只读入口：登录后只能看到被授权的实验，查看与 EVE-NG 同步的拓扑，并在网页里打开已经在运行的设备控制台。不能登录 EVE-NG 管理界面，也不能新建、删除或修改实验。

EVE-NG 管理员账号、会话 cookie 和设备控制台密码只留在服务端。页面源码和接口响应里不会出现它们。

## 架构

浏览器只和这套网页通信。网页后端用自己的账号做登录，再用单独缓存的 EVE-NG 管理员会话去读实验。控制台是一条 WebSocket：后端按当前节点的 `telnet://` 地址去连，访客不能自己指定主机或端口。

```text
浏览器  --登录 / 拓扑 / 终端-->  本服务  --HTTPS API-->  EVE-NG
                                 |
                                 +--telnet-->  正在运行的节点
```

建议把本服务放在能访问 `192.0.2.10` 的内网机器上，对外只暴露本服务的 HTTPS。不要把 EVE-NG 的 443、22 或节点 telnet 端口映射到公网。

## 目录

| 路径 | 作用 |
| --- | --- |
| `backend/app` | FastAPI、授权、EVE-NG 客户端、Telnet 桥 |
| `frontend` | Vue 页面：登录、实验列表、拓扑、终端 |
| `labs.example.yaml` | 实验发布清单示例，不含真实密码 |
| `.env.example` | 环境变量示例 |
| `Dockerfile` / `docker-compose.yml` | 容器运行 |

## 配置

```bash
cp .env.example .env
cp labs.example.yaml labs.yaml
```

`.env` 和 `labs.yaml` 已被 Git 忽略。至少要改这几项：

- `APP_SECRET`：会话签名。可用 `python -c "import secrets; print(secrets.token_urlsafe(32))"` 生成。
- `GUEST_USERS`：访客，例如 `ren:一组密码`。多项用逗号分隔，密码里不要写逗号。
- `APP_ADMIN_USERS`：网页管理员。管理员能看到所有已发布实验，这不是 EVE-NG 的 admin。
- `EVE_USERNAME` / `EVE_PASSWORD`：只在 `MOCK=0` 时使用，仅服务端持有。

密码可以写成 bcrypt（`$2b$` 开头）。生成方式：

```bash
python -c "import bcrypt; print(bcrypt.hashpw(b'你的密码', bcrypt.gensalt()).decode())"
```

`labs.yaml` 里每条实验至少要有 `id`、`path`、`title`。`users` 是可以打开它的访客；管理员不用写进去。`roles` 只影响拓扑上的标签。

设备控制台默认由访客自己输入密码。如果某个实验要由服务端代填，在该实验下设置 `autofill_console_password: true` 和 `console_password`。这项默认关闭，密码不会下发到浏览器，也不会写进日志。

## 启动

需要 Python 3.11+ 和 Node.js 20+。下面的命令在项目根目录执行。

```bash
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt
cd frontend && npm ci && npm run build && cd ..
```

演示模式不连接 EVE-NG。`.env` 里保持 `MOCK=1`，然后：

```bash
.venv/bin/uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8080
```

打开 `http://127.0.0.1:8080`。示例账号是你写在 `.env` 里的访客和管理员。

开发时也可以让前端单独热更新，并把 `/api` 代理到 8080：

```bash
cd frontend && npm run dev
```

然后访问 `http://127.0.0.1:5173`。

### 从演示切到真实 EVE-NG

运行这套服务的机器必须能访问 `https://192.0.2.10` 的 443，以及节点的 telnet 端口。API 使用 HTTPS；证书是自签的，后端会跳过校验。

把 `.env` 改成：

```text
MOCK=0
EVE_BASE_URL=https://192.0.2.10
EVE_USERNAME=你的 EVE 管理员用户名
EVE_PASSWORD=你的 EVE 管理员密码
```

确认 `labs.yaml` 里的 `path` 在 EVE-NG 上存在，例如 `/Example/BD_QinQ.unl`。改完后重启进程。

演示模式会额外注入一个 id 为 `demo-core` 的实验，只给网页管理员看，用来核对授权。真实模式不会注入它。演示里的 `BD_QinQ` 中，S-6 显示为未启动，用来看「设备未启动」的提示；真实模式以 EVE-NG 返回的状态为准。

## 再发布一个实验

不需要改代码，也不用每次改清单。把实验放进 EVE-NG 的 `Shared` 或 `Example` 目录（或它们的子目录）。网页大约每 8 秒重新读取一次这些目录，刷新页面就能看到新实验。已登录的访客和管理员都能打开这里的实验。其他目录，例如 `Users`，不会自动出现。

`labs.yaml` 只给这两个目录里已经存在的实验补充标题、角色或访客范围。路径不在其中的条目不会显示。

如果要给 `Shared` 里的某个实验加角色标签，按它的真实路径写一条，例如：

```yaml
  - id: other-lab
    path: /Shared/OtherLab.unl
    title: 其他实验
    description: 可选说明
    users: [ren]
```

保存文件后，下一次请求就会按新的标题和授权显示。`users` 里没写到的访客看不到这一条；网页管理员仍然看得到。

不在 `Shared` 或 `Example` 里的实验不会出现。直接请求未发布实验会被拒绝。路径里的 `..` 和编码绕过不会被接受。

如果配置里还有、但 EVE-NG 上已经删除，列表里会标成不可用，不能打开控制台。目录检查使用 `GET /api/folders/` 和 `GET /api/folders/<目录名>`，子目录末尾不加斜杠。

## Docker

本机试用和以后搬到内网，用的是同一份 `docker-compose.yml`。它包含网页和远程桌面网关 `guacd`，项目名是 `eve-portal`，不使用宿主机网络，也不会停掉别的容器。网页对外端口默认是 `8207`，容器内部仍监听 `8080`。需要指定网卡时设置 `PORTAL_PUBLISH`，例如 `192.0.2.20:8207`。

搬到内网机器时，复制整个项目目录、`.env` 和 `labs.yaml`，然后：

```bash
cp .env.example .env
cp labs.example.yaml labs.yaml
# 编辑 .env：EVE 地址、EVE 密码、网页账号、APP_SECRET、SHARE_FOLDER
docker compose up -d --build
```

容器和 `guacd` 都必须能访问 EVE-NG 的地址。Windows 远程桌面是由 `guacd` 去连节点当前的 RDP 端口。在 Linux 上如果容器访问不到实验平台，把 `portal` 和 `guacd` 改成宿主机网络，并去掉 `ports`。

现在这台机器如果还是用 uvicorn 直接跑网页，远程桌面需要另外启动网关：

```bash
docker run -d --name eve-guacd --restart unless-stopped -p 4822:4822 guacamole/guacd:1.5.5
```

`.env` 里的 `GUACD_HOST=127.0.0.1` 就是给这种跑法用的。改用 `docker compose` 后，compose 会把它改成容器名 `guacd`。

## 对外反向代理

只把本服务放到 HTTPS 后面，例如：

```nginx
server {
    listen 443 ssl;
    server_name labs.example.com;

    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_read_timeout 1h;
    }
}
```

`Upgrade` 是控制台 WebSocket 需要的。若站点是 HTTPS，把 `COOKIE_SECURE=1`。

## 限制

- 不启停节点，也不修改实验。设备未运行时，页面提示联系管理员。
- 同一实验的同一节点同时只有一个控制台或远程桌面。占用时会提示正在使用的网页用户名。换实验或关闭标签会断开连接并释放锁。
- Windows 节点走远程桌面。设备要先开机。登录账号在桌面里输入，服务不保存这组账号。网络设备仍走原来的 telnet 终端。
- 节点 telnet 端口会在重启后变化。拓扑和控制台每次都读 EVE-NG 当前返回的地址，不写死端口。实验平台暂时不可用时，页面报错，不会拿旧端口去连。
- 控制台会处理 telnet 协商。华为设备可能先发窗口标题，后端会补一次回车，之后才会出现 `Password:`。
- 终端内容不写入日志。

## 测试

```bash
cd backend && ../.venv/bin/pytest
```

演示模式可以核对：未登录不能拉列表或连终端；访客只看到自己的实验；管理员能看到第二个实验；`BD_QinQ` 有 6 台设备和 5 条连线；未运行设备不能开控制台；同一节点的第二个会话会被拒绝，关闭后可以再开。
