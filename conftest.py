"""pytest 全局 fixture：管理 HTTP 客户端和登录 token。

这个文件是接口自动化的"枢纽"，重点看三个东西：
    1. pytest_addoption / pytest_configure —— 注册 --env 参数并切换环境
    2. fixture 的作用域（scope）
    3. 收尾清理（autouse + yield）
"""
import pytest

from common.client import HttpClient
from common.context import Context
from common.logger import logger
from config.settings import settings   # settings 是 Config 对象（不是模块名，别写成 from config import settings）


def pytest_addoption(parser):
    """注册自定义命令行参数。写在这里，pytest 启动时才认识 --env。"""
    parser.addoption(
        "--env",
        action="store",
        default=settings.env,          # 不传就用 config.yaml 里的 default_env
        help=f"运行环境，可选：{settings.available_envs}",
    )


def pytest_configure(config):
    """所有用例跑之前的钩子：在这里把配置切到指定环境。

    为什么放这里？
        它在任何 fixture 之前执行，保证 client 创建时读到的已经是新环境的地址。
    """
    env = config.getoption("--env")
    try:
        settings.configure(env)
    except KeyError as e:
        # UsageError 会让 pytest 输出友好的提示并退出，而不是抛一堆红字堆栈
        raise pytest.UsageError(str(e))


def pytest_report_header(config):
    """在 pytest 输出的最开头加一行 —— 一眼看清这轮跑的是哪个环境。"""
    return (f"运行环境: {settings.env} | "
            f"base_url: {settings.base_url} | "
            f"timeout: {settings.timeout}")


@pytest.fixture(scope="session")
def ctx():
    """变量池：整个测试过程共用一份。

    为什么必须是 session 级？
        变量池的价值就是"上一条用例存进去、下一条用例取出来"。
        如果每条用例都新建一个空池子，谁也取不到别人存的值，extract 就白做了。
    """
    return Context()


@pytest.fixture(scope="session", autouse=True)
def init_context(ctx, token):
    """把登录 token 提前放进变量池，yaml 里就能直接写 ${token}。

    autouse=True：不用在用例里写它的名字，自动生效。
    有了它，yaml 用例就不用先登录一次才能拿到 token 了 ——
    "登录拿 token" 这种公共前置，交给框架做，用例只管自己的业务。
    """
    ctx.set("token", token)
    # 账号也注入变量池：yaml 里写 ${email} / ${password}，换环境只改 config/config.yaml。
    # 之前账号写死在 yaml 里（john@mail.com），一换到 mock 环境就整片红 —— 这就是"配置硬编码"的代价。
    ctx.set("email", settings.user["email"])
    ctx.set("password", settings.user["password"])
    return ctx


@pytest.fixture(scope="session", autouse=True)
def cleanup_test_data(client, ctx):
    """收尾清理：所有用例跑完后，删掉本轮创建的数据。

    autouse=True 表示不用在用例里写名字，自动生效。

    为什么需要它？
        yaml 里的用例是"顺序依赖"的：创建 → 查询 → 删除。
        如果中间某条失败导致后面的"删除"没跑到，商品就残留在测试站了。
        有了这个兜底，不管中间发生什么，结束时都会清干净。
    """
    yield

    # 第一道：逐条删掉用例自己登记的数据（成功的用例才登记）
    for item in ctx.pending_cleanups:
        resp = client.request(
            item["method"], item["path"], headers=item.get("headers") or {}
        )
        logger.info("清理测试数据 %s %s -> %s", item["method"], item["path"], resp.status_code)

    # 第二道：mock 环境兜底清库（2026-12-04 补）
    #   为什么要这一道：负向用例的清理依赖"我预期失败，所以没写进去"这个假设。
    #   实测过一次假设被打破的后果 —— 把 price<=0 改坏后，"price 为零"那条
    #   真的 201 入库了，留下 3 条 auto-zero-*，把 test_价格都是正数 绊红。
    #   兜底比"相信用例会失败"可靠：不管前面发生什么，最后都是干净的表。
    #   只在 mock 环境做：真实环境的库里有别人的数据，绝不能整表清空。
    if settings.env == "mock":
        resp = client.request("POST", "/reset")
        logger.info("兜底清库 POST /reset -> %s", resp.status_code)


@pytest.fixture(scope="session")
def client(ctx):
    """整个测试过程共用一个 HTTP 客户端。

    scope="session" 表示：所有用例加起来只创建一次，而不是每条用例都新建。
    好处：Session 复用了 TCP 连接和 Cookie，跑得更快，也更接近真实用户行为。
    """
    logger.info("=== 测试开始，环境 = %s，base_url = %s ===", settings.env, settings.base_url)
    http = HttpClient(settings.base_url, settings.timeout)
    http.attach_context(ctx)      # 挂上变量池，请求里的 ${xxx} 才会被替换
    yield http
    http.close()
    logger.info("=== 测试结束 ===")


@pytest.fixture(scope="session")
def token(client):
    """登录一次，拿到 token 给所有用例复用 —— 这就是"接口关联"最简单实用的形态。

    关键点：
    1. scope="session"：只登录一次。如果每条用例都登录一遍，慢且容易被限流
    2. 登录失败要在 fixture 里直接报错，否则后面所有用例都会以奇怪的方式失败
    """
    resp = client.post("/auth/login", json={
        "email": settings.user["email"],
        "password": settings.user["password"],
    })
    assert resp.status_code == 201, f"登录失败，状态码 {resp.status_code}，响应 {resp.text}"
    access_token = resp.json()["access_token"]
    logger.info("登录成功，拿到 token: %s...", access_token[:20])
    return access_token


@pytest.fixture(scope="session")
def existing_product(client, ctx, token):
    """造 2 条商品把 id / 名称 / 价格塞进变量池 —— 让下游用例不必依赖「创建商品」那条。

    为什么需要它：
        product_id 原先靠「创建商品」用例的第 ④ 步 extract 提供，于是任何
        没选中那条上游的场景（-k 单跑 / -m 筛选 / xdist 拆到别的进程）都会
        KeyError: 占位符 ${product_id} 没有值。
        把"造前置数据"搬到 fixture 后，用例变成自包含：选中谁都能独立跑。

    为什么造 2 条（2026-12-02 从 1 条改成 2 条）：
        分页用例要断言"第二页拿到的是另一条"，库里只有 1 条时 offset=1 会返回空数组，
        断言就成了"我什么都没测到"。两条是最小的可分页集合。
        价格特意给 99 和 150：既覆盖"小于 100 被 price_min 过滤掉"，也覆盖"边界之上能留下"。

    为什么这里用 f-string 而不是 ${}：
        这是 Python 代码不是 yaml，token 和 pid 都已经在手边，直接拼最直观；
        也不依赖 init_context 的执行先后（json 里的 ${random_str(6)} 仍然由
        client.request 自动渲染，见 common/client.py:30）。
    """
    seeds = []
    for price in (99, 150):
        resp = client.post(
            "/products",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "name": "auto-fixture-${random_str(6)}",
                "price": price,
                "stock": 10,
                "category": "electronics",

            },
        )
        assert resp.status_code == 201, f"前置数据没造出来：{resp.status_code} {resp.text}"
        seeds.append(resp.json())

    first, second = seeds
    ctx.set("product_id", first["id"])
    ctx.set("product_name", first["name"])
    ctx.set("product_price", first["price"])
    ctx.set("product_id_2", second["id"])

    for item in seeds:
        ctx.add_cleanup({
            "method": "DELETE",
            "path": f"/products/{item['id']}",
            "headers": {"Authorization": f"Bearer {token}"},
        })
    logger.info("前置数据已就绪：product_id = %s, product_id_2 = %s", first["id"], second["id"])
    return first["id"]


@pytest.fixture
def auth_client(client, token):
    """带登录态的客户端：请求头里自动带上 Authorization。

    注意这里是 function 级 —— 每条用例用完都把 header 摘掉，
    保证下一条用例是干净的（否则"不需要登录"的用例也会被带上 token，测不准）。

    【现状】用例全部改成 yaml 驱动后，这个 fixture 暂时没人用了 ——
    因为 yaml 里写 `headers: {Authorization: "Bearer ${token}"}` 是一次性的，
    天然不会污染别的用例，比它更省事。保留在这里是为了演示"用完记得摘掉"这个坑
    （把下面 remove_header 注释掉，再跑"不带 token"的用例就会变绿不起来）。
    """
    client.set_header("Authorization", f"Bearer {token}")
    yield client
    client.remove_header("Authorization")
