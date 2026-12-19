# Docker 部署（Linux x86-64）

在可信单用户主机安装 Docker Engine 28+ 和 Compose v2+。从已完成 Docker 发布的 GitHub Release 下载 `docker-compose.yml` 到空目录，在该目录运行以下命令。首次启动需要连接 GHCR，无需登录、克隆源码、手动建卷或填写 .env。

```sh
docker compose up -d
```

用 `docker compose ps` 确认健康后，在宿主机用 Chrome 或 Edge 打开 http://127.0.0.1:18080 。远程主机可使用 `ssh -N -L 18080:127.0.0.1:18080 user@host` 转发。合成 MP4 时保持浏览器打开。禁止向公网或不可信容器开放服务。端口冲突时设置 OPENDIRECTOR_PORT。

发布附件固定版本标签，依赖仓库维持该标签的指向。如需锁定镜像内容，在 .env 设置 `OPENDIRECTOR_IMAGE=ghcr.io/thinkflowlab/opendirector@sha256:<digest>`，将占位符替换为发布说明中的十六进制摘要。仓库模板跟随最新稳定版。可设置 OPENDIRECTOR_IMAGE 指定镜像或摘要。开发者在源码目录运行 `docker build -t opendirector:local .` 后用 `OPENDIRECTOR_IMAGE=opendirector:local docker compose up -d`。离线使用 docker save 和 docker load 传输镜像并明确指定本地标签。

工程和凭据保存在 UID 10001 专用的 opendirector-workspace 卷（/data）。不得挂载原始相册。guard 卷保存工程卷标识，scratch 卷提供 /tmp 磁盘空间，为源文件、导出和并发任务留足空间。仅运行 `docker compose down` 停止并保留卷。禁止用 `down -v` 或批量清理卷，会丢失数据。

### 升级与恢复

先在原目录使用旧模板备份，即使还没有工程也要备份。以下示例使用默认卷，按实际配置替换。每次使用新文件名、回退镜像标签和恢复卷，妥善保管含密钥的备份，预留两份数据的空间。

```sh
set -eu
umask 077
test ! -e workspace.tar
docker volume inspect opendirector-workspace >/dev/null
if docker image inspect opendirector:before-upgrade >/dev/null 2>&1; then exit 1; fi
container=$(docker compose ps -q opendirector)
image=$(docker inspect --format '{{.Image}}' "$container")
docker compose stop
docker run --rm --network none --volumes-from "$container:ro" "$image" \
  sh -ec 'test -f /data/.opendirector/catalog.sqlite3 && tar -C /data -cf - .' > workspace.tar
tar -tf workspace.tar | grep -x './.opendirector/catalog.sqlite3'
docker image tag "$image" opendirector:before-upgrade
docker compose down
```

保留原目录、项目名称、端口和卷名。将旧 compose.yaml 移至备份位置，避免它优先于 docker-compose.yml 加载。下载新版本模板，保留 .env 中自定义配置，并在 .env 设置 `OPENDIRECTOR_EXTERNAL=true`，令升级时缺卷直接失败。自定义卷须指定原 OPENDIRECTOR_VOLUME。旧 OPENDIRECTOR_IMAGE 覆盖值需要指向目标版本。切勿在空目录按新装步骤替代升级，首次接入前无法区分卷丢失与全新安装。

```sh
docker compose pull
docker compose up -d --wait
```

原卷缺失、标识不符或目录不可写时检查卷名、UID 10001 权限、磁盘空间和 `docker compose logs --tail 40`，不要创建空卷替代。回退时保留升级卷和原部署目录，在独立的新目录使用匹配的旧模板与备份，先在原目录停服。恢复后核对工程再续剪。

```sh
set -eu
docker image inspect opendirector:before-upgrade >/dev/null
tar -tf workspace.tar | grep -x './.opendirector/catalog.sqlite3'
if docker volume inspect opendirector-restored >/dev/null 2>&1; then exit 1; fi
docker volume create opendirector-restored
docker run --rm -i --network none -v opendirector-restored:/data opendirector:before-upgrade tar -C /data -xf - < workspace.tar
export OPENDIRECTOR_EXTERNAL=true OPENDIRECTOR_IMAGE=opendirector:before-upgrade OPENDIRECTOR_VOLUME=opendirector-restored
docker compose up -d --no-build --wait
```

将导出值保存到恢复目录的 .env。
