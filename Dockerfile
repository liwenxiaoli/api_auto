# ① 基础镜像：Python 官方的 3.13 精简版
#    - 3.13 要和你 .venv 里的版本一致（否则又踩 CI 那个版本不一致的坑）
#    - slim = 精简版，只有 Python 和运行库，没有 gcc 等编译工具，体积小
FROM python:3.13-slim

# ② 工作目录：容器里的 /app，后面的 COPY / RUN 都在这个目录下执行
#    WORKDIR 相当于先 mkdir /app 再 cd /app
WORKDIR /app

# ③ 先复制依赖文件（只复制 mock/requirements.txt，那 2 行）
#    注意路径：宿主机的 mock/requirements.txt → 容器的 ./requirements.txt
COPY mock/requirements.txt ./requirements.txt

# ④ 装依赖。--no-cache-dir 是不保留 pip 下载缓存，让镜像更小
RUN pip install --no-cache-dir -r requirements.txt

# ⑤ 再复制服务代码。放在装依赖之后是有意的：
#    Docker 按层缓存，代码经常改、依赖很少改。顺序反了会导致每次改代码都重装依赖
COPY mock/app.py ./app.py

# ⑥ 声明端口：只是"文档作用"，告诉读 Dockerfile 的人这服务用 5000
#    真正让宿主机访问到，靠 docker run -p 5000:5000
EXPOSE 5000

# ⑦ 容器启动时执行的命令。必须前台运行 —— 这个进程一退出，容器就停
CMD ["python", "app.py"]
