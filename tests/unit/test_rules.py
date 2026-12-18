"""T1-5 规则引擎测试：12 条规则正/反例、上下文重建、fixture 覆盖与输出契约。"""

from __future__ import annotations

from pathlib import Path

import pytest

from repoguard.ingest.diff_parser import ParsedDiff, parse_unified_diff
from repoguard.models import RULE_CATALOG, RULE_ORDER
from repoguard.rules import DETECTORS, build_rule_context, produce_predictions, run_rules

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_REPO = ROOT / "fixtures" / "java-fixture-repo"


def _to_diff(files: dict[str, str]) -> ParsedDiff:
    parts: list[str] = []
    for path in sorted(files):
        content = files[path].replace("\r\n", "\n").strip("\n")
        lines = content.split("\n")
        body = "\n".join(f"+{line}" for line in lines)
        parts.append(
            f"diff --git a/{path} b/{path}\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            f"+++ b/{path}\n"
            f"@@ -0,0 +1,{len(lines)} @@\n"
            f"{body}\n"
        )
    return parse_unified_diff("".join(parts))


def _run(files: dict[str, str]):
    return run_rules(_to_diff(files))


def _rule_ids(files: dict[str, str]) -> list[str]:
    return [candidate.rule_id for candidate in _run(files)]


def _assert_rule(files: dict[str, str], rule_id: str) -> None:
    assert rule_id in _rule_ids(files)


def _assert_no_rule(files: dict[str, str], rule_id: str) -> None:
    assert rule_id not in _rule_ids(files)


# ---------------------------------------------------------------------------
# TX-001 / TX-002
# ---------------------------------------------------------------------------


TX001_POS = [
    (
        "self-call-with-different-propagation",
        {
            "src/main/java/demo/OrderService.java": """
                package demo;

                import org.springframework.stereotype.Service;
                import org.springframework.transaction.annotation.Propagation;
                import org.springframework.transaction.annotation.Transactional;

                @Service
                public class OrderService {
                    private final OrderMapper orderMapper;

                    public OrderService(OrderMapper orderMapper) {
                        this.orderMapper = orderMapper;
                    }

                    @Transactional
                    public void submit(Long id) {
                        createOrder(id);
                    }

                    @Transactional(propagation = Propagation.REQUIRES_NEW)
                    public void createOrder(Long id) {
                        orderMapper.insert(id);
                    }
                }
            """,
        },
    ),
    (
        "private-transactional-method",
        {
            "src/main/java/demo/OrderService.java": """
                package demo;

                import org.springframework.stereotype.Service;
                import org.springframework.transaction.annotation.Transactional;

                @Service
                public class OrderService {
                    private final OrderMapper orderMapper;

                    @Transactional(rollbackFor = Exception.class)
                    private void settle(Long id) {
                        orderMapper.insert(id);
                    }
                }
            """,
        },
    ),
    (
        "final-transactional-method",
        {
            "src/main/java/demo/OrderService.java": """
                package demo;

                import org.springframework.stereotype.Service;
                import org.springframework.transaction.annotation.Transactional;

                @Service
                public class OrderService {
                    private final OrderMapper orderMapper;

                    @Transactional
                    public final void settle(Long id) {
                        orderMapper.insert(id);
                    }
                }
            """,
        },
    ),
]


@pytest.mark.parametrize("label, files", TX001_POS, ids=[item[0] for item in TX001_POS])
def test_tx001_positives(label, files):
    _assert_rule(files, "TX-001")


TX001_NEG = [
    (
        "cross-bean-call",
        {
            "src/main/java/demo/OrderFacade.java": """
                package demo;

                @Service
                public class OrderFacade {
                    private final OrderTxService orderTxService;

                    @Transactional(rollbackFor = Exception.class)
                    public void createOrder(Order order) {
                        orderTxService.saveOrderItem(order);
                    }
                }
            """,
            "src/main/java/demo/OrderTxService.java": """
                package demo;

                @Service
                public class OrderTxService {
                    @Transactional(propagation = Propagation.REQUIRES_NEW, rollbackFor = Exception.class)
                    public void saveOrderItem(Order order) {
                    }
                }
            """,
        },
    ),
    (
        "aspectj-mode-across-files",
        {
            "src/main/java/demo/TxConfig.java": """
                package demo;

                @Configuration
                @EnableTransactionManagement(mode = AdviceMode.ASPECTJ)
                public class TxConfig {
                }
            """,
            "src/main/java/demo/OrderService.java": """
                package demo;

                @Service
                public class OrderService {
                    @Transactional
                    public void submit() {
                        createOrder();
                    }

                    @Transactional(propagation = Propagation.REQUIRES_NEW)
                    public void createOrder() {
                    }
                }
            """,
        },
    ),
    (
        "same-transaction-semantics",
        {
            "src/main/java/demo/OrderService.java": """
                package demo;

                @Service
                public class OrderService {
                    @Transactional
                    public void submit() {
                        createOrder();
                    }

                    @Transactional
                    public void createOrder() {
                    }
                }
            """,
        },
    ),
]


@pytest.mark.parametrize("label, files", TX001_NEG, ids=[item[0] for item in TX001_NEG])
def test_tx001_negatives(label, files):
    _assert_no_rule(files, "TX-001")


TX002_POS = [
    (
        "declared-checked-exception",
        {
            "src/main/java/demo/OrderService.java": """
                package demo;

                @Service
                public class OrderService {
                    @Transactional
                    public void export() throws IOException {
                        exporter.export();
                    }
                }
            """,
        },
    ),
    (
        "catch-and-rethrow-checked",
        {
            "src/main/java/demo/RefundService.java": """
                package demo;

                @Service
                public class RefundService {
                    @Transactional
                    public void refund(Long id) throws BizException {
                        try {
                            refundMapper.insert(id);
                        } catch (IOException e) {
                            throw new BizException("refund failed", e);
                        }
                    }
                }

                class BizException extends Exception {
                    BizException(String message, Throwable cause) {
                        super(message, cause);
                    }
                }
            """,
        },
    ),
    (
        "explicit-throw-checked",
        {
            "src/main/java/demo/OrderService.java": """
                package demo;

                @Service
                public class OrderService {
                    @Transactional
                    public void write() throws SQLException {
                        throw new SQLException("db error");
                    }
                }
            """,
        },
    ),
]


@pytest.mark.parametrize("label, files", TX002_POS, ids=[item[0] for item in TX002_POS])
def test_tx002_positives(label, files):
    _assert_rule(files, "TX-002")


TX002_NEG = [
    (
        "rollback-for-exception",
        {
            "src/main/java/demo/OrderService.java": """
                package demo;

                @Service
                public class OrderService {
                    @Transactional(rollbackFor = Exception.class)
                    public void export() throws IOException {
                        exporter.export();
                    }
                }
            """,
        },
    ),
    (
        "runtime-exception-only",
        {
            "src/main/java/demo/OrderService.java": """
                package demo;

                @Service
                public class OrderService {
                    @Transactional
                    public void fail() throws IllegalStateException {
                        throw new IllegalStateException("bad");
                    }
                }
            """,
        },
    ),
    (
        "checked-exception-swallowed",
        {
            "src/main/java/demo/OrderService.java": """
                package demo;

                @Service
                public class OrderService {
                    @Transactional
                    public void importOrder(Order order) throws IOException {
                        try {
                            reportExporter.export(order);
                        } catch (IOException e) {
                            log.warn("export failed, continue", e);
                        }
                        orderMapper.insert(order);
                    }
                }
            """,
        },
    ),
    (
        "no-rollback-for-configured",
        {
            "src/main/java/demo/OrderService.java": """
                package demo;

                @Service
                public class OrderService {
                    @Transactional(noRollbackFor = IOException.class)
                    public void load() throws IOException {
                        loader.load();
                    }
                }
            """,
        },
    ),
]


@pytest.mark.parametrize("label, files", TX002_NEG, ids=[item[0] for item in TX002_NEG])
def test_tx002_negatives(label, files):
    _assert_no_rule(files, "TX-002")


# ---------------------------------------------------------------------------
# MB-001 / MB-002
# ---------------------------------------------------------------------------


MB001_POS = [
    (
        "for-loop-mapper-query",
        {
            "src/main/java/demo/OrderQueryService.java": """
                package demo;

                @Service
                public class OrderQueryService {
                    private final OrderItemMapper orderItemMapper;

                    public List<Order> listOrders(Long userId) {
                        List<Order> orders = orderMapper.selectByUserId(userId);
                        for (Order order : orders) {
                            order.setItems(orderItemMapper.selectByOrderId(order.getId()));
                        }
                        return orders;
                    }
                }
            """,
        },
    ),
    (
        "foreach-lambda-mapper-query",
        {
            "src/main/java/demo/OrderFillService.java": """
                package demo;

                @Service
                public class OrderFillService {
                    private final OrderItemMapper orderItemMapper;

                    public void fillItems(List<Order> orders) {
                        orders.forEach(order -> {
                            order.setItems(orderItemMapper.selectByOrderId(order.getId()));
                        });
                    }
                }
            """,
        },
    ),
    (
        "xml-collection-select",
        {
            "src/main/resources/mapper/OrderMapper.xml": """
                <?xml version="1.0" encoding="UTF-8" ?>
                <mapper namespace="demo.OrderMapper">
                    <resultMap id="orderWithItems" type="demo.Order">
                        <collection property="items" column="id" select="selectItemsByOrderId"/>
                    </resultMap>
                </mapper>
            """,
        },
    ),
]


@pytest.mark.parametrize("label, files", MB001_POS, ids=[item[0] for item in MB001_POS])
def test_mb001_positives(label, files):
    _assert_rule(files, "MB-001")


MB001_NEG = [
    (
        "loop-local-map-lookup",
        {
            "src/main/java/demo/OrderLocalLoopService.java": """
                package demo;

                @Service
                public class OrderLocalLoopService {
                    public void fillItems(List<Order> orders, Map<Long, List<OrderItem>> itemMap) {
                        for (Order order : orders) {
                            order.setItems(itemMap.getOrDefault(order.getId(), List.of()));
                        }
                    }
                }
            """,
        },
    ),
    (
        "batch-query-before-loop",
        {
            "src/main/java/demo/OrderBatchService.java": """
                package demo;

                @Service
                public class OrderBatchService {
                    private final OrderItemMapper orderItemMapper;

                    public void fillItems(List<Order> orders) {
                        Map<Long, List<OrderItem>> itemMap = orderItemMapper.selectByOrderIds(
                                orders.stream().map(Order::getId).toList())
                                .stream()
                                .collect(Collectors.groupingBy(OrderItem::getOrderId));
                        for (Order order : orders) {
                            order.setItems(itemMap.getOrDefault(order.getId(), List.of()));
                        }
                    }
                }
            """,
        },
    ),
    (
        "query-only-in-loop-header",
        {
            "src/main/java/demo/OrderHeaderService.java": """
                package demo;

                @Service
                public class OrderHeaderService {
                    public void refresh() {
                        for (Order order : orderMapper.selectAll()) {
                            cache.put(order.getId(), order);
                        }
                    }
                }
            """,
        },
    ),
    (
        "stream-collect-chain-without-lambda-query",
        {
            "src/main/java/demo/OrderBatchQueryService.java": """
                package demo;

                @Service
                public class OrderBatchQueryService {
                    private final OrderMapper orderMapper;
                    private final OrderItemMapper orderItemMapper;

                    public List<Order> listOrders(Long userId) {
                        List<Order> orders = orderMapper.selectByUserId(userId);
                        List<Long> orderIds = orders.stream().map(Order::getId).toList();
                        Map<Long, List<OrderItem>> itemMap = orderItemMapper.selectByOrderIds(orderIds)
                                .stream()
                                .collect(Collectors.groupingBy(OrderItem::getOrderId));
                        orders.forEach(order ->
                                order.setItems(itemMap.getOrDefault(order.getId(), List.of())));
                        return orders;
                    }
                }
            """,
        },
    ),
]


@pytest.mark.parametrize("label, files", MB001_NEG, ids=[item[0] for item in MB001_NEG])
def test_mb001_negatives(label, files):
    _assert_no_rule(files, "MB-001")


MB002_POS = [
    (
        "xml-like-placeholder",
        {
            "src/main/resources/mapper/OrderMapper.xml": """
                <mapper namespace="demo.OrderMapper">
                    <select id="searchByName" resultType="demo.Order">
                        SELECT id, name FROM orders WHERE name LIKE '%${keyword}%'
                    </select>
                </mapper>
            """,
        },
    ),
    (
        "xml-order-by-placeholder",
        {
            "src/main/resources/mapper/OrderMapper.xml": """
                <mapper namespace="demo.OrderMapper">
                    <select id="listSorted" resultType="demo.Order">
                        SELECT id, name FROM orders ORDER BY ${sortColumn}
                    </select>
                </mapper>
            """,
        },
    ),
    (
        "java-select-annotation-placeholder",
        {
            "src/main/java/demo/OrderMapper.java": """
                package demo;

                @Mapper
                public interface OrderMapper {
                    @Select("SELECT * FROM orders WHERE status = 1 ORDER BY ${orderBy}")
                    List<Order> selectByKeyword(String keyword);
                }
            """,
        },
    ),
]


@pytest.mark.parametrize("label, files", MB002_POS, ids=[item[0] for item in MB002_POS])
def test_mb002_positives(label, files):
    _assert_rule(files, "MB-002")


MB002_NEG = [
    (
        "hash-placeholder-only",
        {
            "src/main/resources/mapper/OrderMapper.xml": """
                <mapper namespace="demo.OrderMapper">
                    <select id="search" resultType="demo.Order">
                        SELECT id, user_id, amount FROM orders WHERE status = #{status}
                    </select>
                </mapper>
            """,
        },
    ),
    (
        "server-whitelist-and-direction-guard",
        {
            "src/main/resources/mapper/OrderMapper.xml": """
                <mapper namespace="demo.OrderMapper">
                    <select id="searchOrders" resultType="demo.Order">
                        SELECT id, user_id, amount FROM orders WHERE status = #{status}
                        ORDER BY ${sortColumn} ${sortDirection}
                    </select>
                </mapper>
            """,
            "src/main/java/demo/OrderSearchService.java": """
                package demo;

                @Service
                public class OrderSearchService {
                    private static final Map<String, String> SORT_COLUMNS = Map.of(
                            "createdAt", "created_at",
                            "amount", "amount"
                    );

                    public List<Order> search(String sortField, String sortOrder) {
                        String column = SORT_COLUMNS.get(sortField);
                        if (column == null) {
                            throw new IllegalArgumentException("unsupported sort field");
                        }
                        String direction = "ASC".equalsIgnoreCase(sortOrder) ? "ASC" : "DESC";
                        return orderMapper.searchOrders(column, direction);
                    }
                }
            """,
        },
    ),
    (
        "constant-like-server-value",
        {
            "src/main/resources/mapper/OrderMapper.xml": """
                <mapper namespace="demo.OrderMapper">
                    <select id="listOrders" resultType="demo.Order">
                        SELECT id FROM orders ORDER BY ${ORDER_BY_COLUMN}
                    </select>
                </mapper>
            """,
        },
    ),
    (
        "placeholder-inside-xml-comment",
        {
            "src/main/resources/mapper/OrderMapper.xml": """
                <mapper namespace="demo.OrderMapper">
                    <!-- ORDER BY ${ignoredInComment} -->
                    <select id="find" resultType="demo.Order">
                        SELECT id FROM orders WHERE id = #{id}
                    </select>
                </mapper>
            """,
        },
    ),
]


@pytest.mark.parametrize("label, files", MB002_NEG, ids=[item[0] for item in MB002_NEG])
def test_mb002_negatives(label, files):
    _assert_no_rule(files, "MB-002")


# ---------------------------------------------------------------------------
# CA-001 / CA-002 / CA-003
# ---------------------------------------------------------------------------

_CACHE_GUARDED_SOURCE = """
    package demo;

    import java.util.concurrent.TimeUnit;
    import org.springframework.data.redis.core.StringRedisTemplate;
    import org.springframework.stereotype.Service;

    @Service
    public class ProductService {
        private final ProductMapper productMapper;
        private final StringRedisTemplate redisTemplate;

        public ProductService(ProductMapper productMapper, StringRedisTemplate redisTemplate) {
            this.productMapper = productMapper;
            this.redisTemplate = redisTemplate;
        }

        public Product getProduct(Long id) {
            String key = "product:" + id;
            Product cached = (Product) redisTemplate.opsForValue().get(key);
            if (cached != null) {
                return cached;
            }
            Product product = productMapper.selectById(id);
            if (product != null) {
                redisTemplate.opsForValue().set(key, product, 30, TimeUnit.MINUTES);
            }
            return product;
        }
    }
"""

CA001_POS = [
    (
        "guarded-non-null-write",
        {"src/main/java/demo/ProductService.java": _CACHE_GUARDED_SOURCE},
    ),
    (
        "with-redisson-lock-but-still-no-null-cache",
        {
            "src/main/java/demo/ProductLockService.java": """
                package demo;

                import java.util.concurrent.TimeUnit;
                import org.redisson.api.RLock;
                import org.redisson.api.RedissonClient;
                import org.springframework.data.redis.core.StringRedisTemplate;
                import org.springframework.stereotype.Service;

                @Service
                public class ProductLockService {
                    private final ProductMapper productMapper;
                    private final StringRedisTemplate redisTemplate;
                    private final RedissonClient redissonClient;

                    public Product getProduct(Long id) {
                        String key = "product:" + id;
                        Product cached = (Product) redisTemplate.opsForValue().get(key);
                        if (cached != null) {
                            return cached;
                        }
                        RLock lock = redissonClient.getLock("lock:product:" + id);
                        lock.lock();
                        try {
                            cached = (Product) redisTemplate.opsForValue().get(key);
                            if (cached != null) {
                                return cached;
                            }
                            Product product = productMapper.selectById(id);
                            if (product != null) {
                                redisTemplate.opsForValue().set(key, product, 30, TimeUnit.MINUTES);
                            }
                            return product;
                        } finally {
                            lock.unlock();
                        }
                    }
                }
            """,
        },
    ),
    (
        "early-return-on-null",
        {
            "src/main/java/demo/ProductService.java": """
                package demo;

                @Service
                public class ProductService {
                    public Product getProduct(Long id) {
                        String key = "product:" + id;
                        Product cached = (Product) redisTemplate.opsForValue().get(key);
                        if (cached != null) {
                            return cached;
                        }
                        Product product = productMapper.selectById(id);
                        if (product == null) {
                            return null;
                        }
                        redisTemplate.opsForValue().set(key, product, 30, TimeUnit.MINUTES);
                        return product;
                    }
                }
            """,
        },
    ),
]


@pytest.mark.parametrize("label, files", CA001_POS, ids=[item[0] for item in CA001_POS])
def test_ca001_positives(label, files):
    _assert_rule(files, "CA-001")


CA001_NEG = [
    (
        "null-sentinel-cached",
        {
            "src/main/java/demo/ProductService.java": """
                package demo;

                @Service
                public class ProductService {
                    private static final Product NULL_SENTINEL = new Product();

                    public Product getProduct(Long id) {
                        String key = "product:" + id;
                        Product cached = (Product) redisTemplate.opsForValue().get(key);
                        if (cached == NULL_SENTINEL) {
                            return null;
                        }
                        if (cached != null) {
                            return cached;
                        }
                        Product product = productMapper.selectById(id);
                        redisTemplate.opsForValue().set(
                                key, product == null ? NULL_SENTINEL : product, 60, TimeUnit.SECONDS);
                        return product;
                    }
                }
            """,
        },
    ),
    (
        "bloom-filter-protection",
        {
            "src/main/java/demo/ProductService.java": """
                package demo;

                @Service
                public class ProductService {
                    public Product getProduct(Long id) {
                        if (!bloomFilter.mightContain(id)) {
                            return null;
                        }
                        String key = "product:" + id;
                        Product cached = (Product) redisTemplate.opsForValue().get(key);
                        if (cached != null) {
                            return cached;
                        }
                        Product product = productMapper.selectById(id);
                        if (product != null) {
                            redisTemplate.opsForValue().set(key, product, 30, TimeUnit.MINUTES);
                        }
                        return product;
                    }
                }
            """,
        },
    ),
    (
        "list-return-type-not-single-key",
        {
            "src/main/java/demo/ProductService.java": """
                package demo;

                @Service
                public class ProductService {
                    public List<Product> listProducts() {
                        List<Product> cached = (List<Product>) redisTemplate.opsForValue().get("products");
                        if (cached != null) {
                            return cached;
                        }
                        List<Product> products = productMapper.selectAll();
                        if (products != null) {
                            redisTemplate.opsForValue().set("products", products, 30, TimeUnit.MINUTES);
                        }
                        return products;
                    }
                }
            """,
        },
    ),
]


@pytest.mark.parametrize("label, files", CA001_NEG, ids=[item[0] for item in CA001_NEG])
def test_ca001_negatives(label, files):
    _assert_no_rule(files, "CA-001")


CA002_POS = [
    (
        "unconditional-writeback-without-lock",
        {
            "src/main/java/demo/ProductService.java": """
                package demo;

                @Service
                public class ProductService {
                    public Product getProduct(Long id) {
                        String key = "product:" + id;
                        Product cached = (Product) redisTemplate.opsForValue().get(key);
                        if (cached != null) {
                            return cached;
                        }
                        Product product = productMapper.selectById(id);
                        redisTemplate.opsForValue().set(key, product, 30, TimeUnit.MINUTES);
                        return product;
                    }
                }
            """,
        },
    ),
    (
        "guarded-writeback-without-lock",
        {"src/main/java/demo/ProductService.java": _CACHE_GUARDED_SOURCE},
    ),
    (
        "cache-abstraction-writeback-without-lock",
        {
            "src/main/java/demo/ProductService.java": """
                package demo;

                @Service
                public class ProductService {
                    private final ProductMapper productMapper;
                    private final Cache cache;

                    public Product getProduct(Long id) {
                        String key = "product:" + id;
                        Product cached = cache.get(key);
                        if (cached != null) {
                            return cached;
                        }
                        Product product = productMapper.selectById(id);
                        if (product != null) {
                            cache.put(key, product);
                        }
                        return product;
                    }
                }
            """,
        },
    ),
]


@pytest.mark.parametrize("label, files", CA002_POS, ids=[item[0] for item in CA002_POS])
def test_ca002_positives(label, files):
    _assert_rule(files, "CA-002")


CA002_NEG = [
    (
        "synchronized-double-check",
        {
            "src/main/java/demo/ProductService.java": """
                package demo;

                @Service
                public class ProductService {
                    public synchronized Product getProduct(Long id) {
                        String key = "product:" + id;
                        Product cached = (Product) redisTemplate.opsForValue().get(key);
                        if (cached != null) {
                            return cached;
                        }
                        Product product = productMapper.selectById(id);
                        if (product != null) {
                            redisTemplate.opsForValue().set(key, product, 30, TimeUnit.MINUTES);
                        }
                        return product;
                    }
                }
            """,
        },
    ),
    (
        "no-cache-writeback",
        {
            "src/main/java/demo/ProductService.java": """
                package demo;

                @Service
                public class ProductService {
                    public Product getProduct(Long id) {
                        Product cached = (Product) redisTemplate.opsForValue().get("product:" + id);
                        if (cached != null) {
                            return cached;
                        }
                        return productMapper.selectById(id);
                    }
                }
            """,
        },
    ),
    (
        "logical-expire-singleflight-marker",
        {
            "src/main/java/demo/ProductService.java": """
                package demo;

                @Service
                public class ProductService {
                    private static final boolean logicalExpire = true;

                    public Product getProduct(Long id) {
                        String key = "product:" + id;
                        Product cached = (Product) redisTemplate.opsForValue().get(key);
                        if (cached != null) {
                            return cached;
                        }
                        Product product = productMapper.selectById(id);
                        if (product != null) {
                            redisTemplate.opsForValue().set(key, product, 30, TimeUnit.MINUTES);
                        }
                        return product;
                    }
                }
            """,
        },
    ),
]


@pytest.mark.parametrize("label, files", CA002_NEG, ids=[item[0] for item in CA002_NEG])
def test_ca002_negatives(label, files):
    _assert_no_rule(files, "CA-002")


CA003_POS = [
    (
        "cacheable-method-db-update-without-evict",
        {
            "src/main/java/demo/ProductPriceService.java": """
                package demo;

                import java.math.BigDecimal;
                import org.springframework.cache.annotation.Cacheable;
                import org.springframework.stereotype.Service;
                import org.springframework.transaction.annotation.Transactional;

                @Service
                public class ProductPriceService {
                    private final ProductMapper productMapper;

                    @Cacheable(cacheNames = "product", key = "#id")
                    public Product getProduct(Long id) {
                        return productMapper.selectById(id);
                    }

                    @Transactional(rollbackFor = Exception.class)
                    public void updatePrice(Long productId, BigDecimal price) {
                        productMapper.updatePrice(productId, price);
                    }
                }
            """,
        },
    ),
    (
        "write-cache-before-db-update",
        {
            "src/main/java/demo/ProductWriteService.java": """
                package demo;

                import java.math.BigDecimal;
                import java.util.concurrent.TimeUnit;
                import org.springframework.data.redis.core.StringRedisTemplate;
                import org.springframework.stereotype.Service;
                import org.springframework.transaction.annotation.Transactional;

                @Service
                public class ProductWriteService {
                    private final ProductMapper productMapper;
                    private final StringRedisTemplate redisTemplate;

                    @Transactional(rollbackFor = Exception.class)
                    public void updatePrice(Long productId, BigDecimal price) {
                        redisTemplate.opsForValue().set(
                                "product:" + productId, price, 30, TimeUnit.MINUTES);
                        productMapper.updatePrice(productId, price);
                    }
                }
            """,
        },
    ),
    (
        "manual-cache-class-db-update-without-invalidation",
        {"src/main/java/demo/ProductCacheService.java": """
            package demo;

            import java.util.concurrent.TimeUnit;
            import org.springframework.stereotype.Service;

            @Service
            public class ProductCacheService {
                public Product getProduct(Long id) {
                    String key = "product:" + id;
                    Product cached = (Product) redisTemplate.opsForValue().get(key);
                    if (cached != null) {
                        return cached;
                    }
                    Product product = productMapper.selectById(id);
                    if (product != null) {
                        redisTemplate.opsForValue().set(key, product, 30, TimeUnit.MINUTES);
                    }
                    return product;
                }

                public void updateProduct(Long id, Product product) {
                    productMapper.updateById(product);
                }
            }
        """},
    ),
]


@pytest.mark.parametrize("label, files", CA003_POS, ids=[item[0] for item in CA003_POS])
def test_ca003_positives(label, files):
    _assert_rule(files, "CA-003")


CA003_NEG = [
    (
        "cache-evict-same-cache-name",
        {
            "src/main/java/demo/ProductPriceService.java": """
                package demo;

                @Service
                public class ProductPriceService {
                    @Cacheable(cacheNames = "product", key = "#id")
                    public Product getProduct(Long id) {
                        return productMapper.selectById(id);
                    }

                    @CacheEvict(cacheNames = "product", key = "#id")
                    public void updatePrice(Long productId, BigDecimal price) {
                        productMapper.updatePrice(productId, price);
                    }
                }
            """,
        },
    ),
    (
        "after-commit-delete-cache",
        {
            "src/main/java/demo/ProductPriceService.java": """
                package demo;

                @Service
                public class ProductPriceService {
                    @Cacheable(cacheNames = "product", key = "#id")
                    public Product getProduct(Long id) {
                        return productMapper.selectById(id);
                    }

                    @Transactional
                    public void updatePrice(Long productId, BigDecimal price) {
                        productMapper.updatePrice(productId, price);
                        TransactionSynchronizationManager.registerSynchronization(
                                new TransactionSynchronization() {
                                    @Override
                                    public void afterCommit() {
                                        redisTemplate.delete("product:" + productId);
                                    }
                                });
                    }
                }
            """,
        },
    ),
    (
        "cache-put-updates-cache",
        {
            "src/main/java/demo/ProductPriceService.java": """
                package demo;

                @Service
                public class ProductPriceService {
                    @CachePut(cacheNames = "product", key = "#productId")
                    public Product updatePrice(Long productId, BigDecimal price) {
                        productMapper.updatePrice(productId, price);
                        return productMapper.selectById(productId);
                    }
                }
            """,
        },
    ),
    (
        "no-cache-context",
        {
            "src/main/java/demo/ProductPriceService.java": """
                package demo;

                @Service
                public class ProductPriceService {
                    public void updatePrice(Long productId, BigDecimal price) {
                        productMapper.updatePrice(productId, price);
                    }
                }
            """,
        },
    ),
]


@pytest.mark.parametrize("label, files", CA003_NEG, ids=[item[0] for item in CA003_NEG])
def test_ca003_negatives(label, files):
    _assert_no_rule(files, "CA-003")


# ---------------------------------------------------------------------------
# LK-001 / MQ-001
# ---------------------------------------------------------------------------


LK001_POS = [
    (
        "fixed-owner-and-plain-delete",
        {
            "src/main/java/demo/LockService.java": """
                package demo;

                @Service
                public class LockService {
                    private final StringRedisTemplate redisTemplate;

                    public void withLock(String key) {
                        Boolean locked = redisTemplate.opsForValue()
                                .setIfAbsent(key, "1", 30, TimeUnit.SECONDS);
                        if (!Boolean.TRUE.equals(locked)) {
                            throw new IllegalStateException("lock busy");
                        }
                        try {
                            business();
                        } finally {
                            redisTemplate.delete(key);
                        }
                    }
                }
            """,
        },
    ),
    (
        "no-ttl",
        {
            "src/main/java/demo/LockService.java": """
                package demo;

                @Service
                public class LockService {
                    public void withLock(String key) {
                        String token = UUID.randomUUID().toString();
                        Boolean locked = redisTemplate.opsForValue().setIfAbsent(key, token);
                        if (!Boolean.TRUE.equals(locked)) {
                            return;
                        }
                        business();
                    }
                }
            """,
        },
    ),
    (
        "unlock-outside-finally",
        {
            "src/main/java/demo/LockService.java": """
                package demo;

                @Service
                public class LockService {
                    public void withLock(String key) {
                        String token = UUID.randomUUID().toString();
                        Boolean locked = redisTemplate.opsForValue()
                                .setIfAbsent(key, token, 30, TimeUnit.SECONDS);
                        if (!Boolean.TRUE.equals(locked)) {
                            return;
                        }
                        try {
                            business();
                        } catch (Exception e) {
                            log.warn("business failed", e);
                        }
                        redisTemplate.delete(key);
                    }
                }
            """,
        },
    ),
]


@pytest.mark.parametrize("label, files", LK001_POS, ids=[item[0] for item in LK001_POS])
def test_lk001_positives(label, files):
    _assert_rule(files, "LK-001")


LK001_NEG = [
    (
        "redisson-rlock",
        {
            "src/main/java/demo/LockService.java": """
                package demo;

                @Service
                public class LockService {
                    public void withLock(String key) {
                        RLock lock = redissonClient.getLock("lock:" + key);
                        lock.lock();
                        try {
                            business();
                        } finally {
                            lock.unlock();
                        }
                    }
                }
            """,
        },
    ),
    (
        "lua-unlock-token-ttl-finally",
        {
            "src/main/java/demo/LockService.java": """
                package demo;

                @Service
                public class LockService {
                    private static final DefaultRedisScript<Long> UNLOCK_SCRIPT = new DefaultRedisScript<>(
                            "if redis.call('get', KEYS[1]) == ARGV[1] then " +
                            "return redis.call('del', KEYS[1]) else return 0 end",
                            Long.class);

                    public void withLock(String key) {
                        String token = UUID.randomUUID().toString();
                        Boolean locked = redisTemplate.opsForValue()
                                .setIfAbsent(key, token, 30, TimeUnit.SECONDS);
                        if (!Boolean.TRUE.equals(locked)) {
                            throw new IllegalStateException("lock busy");
                        }
                        try {
                            business();
                        } finally {
                            redisTemplate.execute(UNLOCK_SCRIPT, List.of(key), token);
                        }
                    }
                }
            """,
        },
    ),
    (
        "encapsulated-lock-template",
        {
            "src/main/java/demo/LockService.java": """
                package demo;

                @Service
                public class LockService {
                    public void withLock(String key) {
                        lockTemplate.executeWithLock(key, () -> business());
                    }
                }
            """,
        },
    ),
]


@pytest.mark.parametrize("label, files", LK001_NEG, ids=[item[0] for item in LK001_NEG])
def test_lk001_negatives(label, files):
    _assert_no_rule(files, "LK-001")


MQ001_POS = [
    (
        "rabbit-listener-insert",
        {
            "src/main/java/demo/CouponConsumer.java": """
                package demo;

                @Component
                public class CouponConsumer {
                    private final CouponMapper couponMapper;

                    @RabbitListener(queues = "coupon.grant")
                    public void onMessage(CouponMessage message) {
                        couponMapper.insert(new CouponRecord(message.getUserId(), message.getCouponId()));
                    }
                }
            """,
        },
    ),
    (
        "rocketmq-listener-update-balance",
        {
            "src/main/java/demo/PointsConsumer.java": """
                package demo;

                @Component
                public class PointsConsumer {
                    private final AccountMapper accountMapper;

                    @RocketMQMessageListener(topic = "points.deduct", consumerGroup = "points-group")
                    public void onMessage(PointsMessage message) {
                        accountMapper.updateBalance(message.getUserId(), message.getAmount());
                    }
                }
            """,
        },
    ),
    (
        "kafka-listener-multiple-side-effects",
        {
            "src/main/java/demo/PointsConsumer.java": """
                package demo;

                @Component
                public class PointsConsumer {
                    private final PointsService pointsService;
                    private final PointsMapper pointsMapper;

                    @KafkaListener(topics = "points.add")
                    public void onMessage(PointsMessage message) {
                        pointsService.addPoints(message.getUserId(), message.getAmount());
                        pointsMapper.insert(message.getUserId(), message.getAmount());
                    }
                }
            """,
        },
    ),
]


@pytest.mark.parametrize("label, files", MQ001_POS, ids=[item[0] for item in MQ001_POS])
def test_mq001_positives(label, files):
    _assert_rule(files, "MQ-001")


MQ001_NEG = [
    (
        "message-id-dedup-table",
        {
            "src/main/java/demo/CouponConsumer.java": """
                package demo;

                @Component
                public class CouponConsumer {
                    @RabbitListener(queues = "coupon.grant")
                    public void onMessage(CouponMessage message) {
                        if (dedupMapper.insertIfAbsent(message.getMessageId()) == 0) {
                            return;
                        }
                        couponMapper.insert(new CouponRecord(message.getUserId(), message.getCouponId()));
                    }
                }
            """,
        },
    ),
    (
        "natural-idempotent-conditional-update",
        {
            "src/main/java/demo/OrderStateConsumer.java": """
                package demo;

                @Component
                public class OrderStateConsumer {
                    @RabbitListener(queues = "order.delivered")
                    public void onMessage(OrderDeliveredMessage message) {
                        orderMapper.updateStatusIfPending(message.getOrderId(), OrderStatus.DELIVERED);
                    }
                }
            """,
        },
    ),
    (
        "read-only-listener",
        {
            "src/main/java/demo/OrderAuditConsumer.java": """
                package demo;

                @Component
                public class OrderAuditConsumer {
                    @RabbitListener(queues = "order.audit")
                    public void onMessage(OrderMessage message) {
                        log.info("received order {}", message.getOrderId());
                        orderMapper.selectById(message.getOrderId());
                    }
                }
            """,
        },
    ),
]


@pytest.mark.parametrize("label, files", MQ001_NEG, ids=[item[0] for item in MQ001_NEG])
def test_mq001_negatives(label, files):
    _assert_no_rule(files, "MQ-001")


# ---------------------------------------------------------------------------
# CC-001 / CC-002
# ---------------------------------------------------------------------------


CC001_POS = [
    (
        "executors-new-fixed-thread-pool",
        {
            "src/main/java/demo/ReportExportService.java": """
                package demo;

                @Service
                public class ReportExportService {
                    private final ExecutorService executor = Executors.newFixedThreadPool(8);
                }
            """,
        },
    ),
    (
        "executors-new-cached-thread-pool",
        {
            "src/main/java/demo/ReportExportService.java": """
                package demo;

                @Service
                public class ReportExportService {
                    private final ExecutorService executor = Executors.newCachedThreadPool();
                }
            """,
        },
    ),
    (
        "executors-new-single-thread-executor",
        {
            "src/main/java/demo/ReportExportService.java": """
                package demo;

                @Service
                public class ReportExportService {
                    private final ExecutorService executor = Executors.newSingleThreadExecutor();
                }
            """,
        },
    ),
    (
        "unbounded-thread-pool-executor",
        {
            "src/main/java/demo/ImportExecutorConfig.java": """
                package demo;

                @Configuration
                public class ImportExecutorConfig {
                    @Bean
                    public ExecutorService importExecutor() {
                        return new ThreadPoolExecutor(
                                2,
                                Integer.MAX_VALUE,
                                60,
                                TimeUnit.SECONDS,
                                new LinkedBlockingQueue<>());
                    }
                }
            """,
        },
    ),
]


@pytest.mark.parametrize("label, files", CC001_POS, ids=[item[0] for item in CC001_POS])
def test_cc001_positives(label, files):
    _assert_rule(files, "CC-001")


CC001_NEG = [
    (
        "bounded-pool-with-factory-and-rejection",
        {
            "src/main/java/demo/ImportExecutorConfig.java": """
                package demo;

                @Configuration
                public class ImportExecutorConfig {
                    @Bean
                    public ExecutorService importExecutor() {
                        return new ThreadPoolExecutor(
                                4,
                                8,
                                60,
                                TimeUnit.SECONDS,
                                new ArrayBlockingQueue<>(200),
                                r -> new Thread(r, "order-import"),
                                new ThreadPoolExecutor.CallerRunsPolicy());
                    }
                }
            """,
        },
    ),
    (
        "virtual-threads-and-injected-bounded-bean",
        {
            "src/main/java/demo/VirtualThreadService.java": """
                package demo;

                @Service
                public class VirtualThreadService {
                    private final ExecutorService executor = Executors.newVirtualThreadPerTaskExecutor();
                    private final ThreadPoolTaskExecutor boundedExecutor;

                    public VirtualThreadService(ThreadPoolTaskExecutor boundedExecutor) {
                        this.boundedExecutor = boundedExecutor;
                    }

                    public void run(Runnable task) {
                        executor.submit(task);
                        boundedExecutor.execute(task);
                    }
                }
            """,
        },
    ),
    (
        "bounded-queue-seven-args",
        {
            "src/main/java/demo/BoundedExecutorFactory.java": """
                package demo;

                @Configuration
                public class BoundedExecutorFactory {
                    @Bean
                    public ExecutorService build() {
                        return new ThreadPoolExecutor(
                                2,
                                16,
                                60L,
                                TimeUnit.SECONDS,
                                new LinkedBlockingQueue<>(500),
                                new NamedThreadFactory("bounded-"),
                                new ThreadPoolExecutor.AbortPolicy());
                    }
                }
            """,
        },
    ),
]


@pytest.mark.parametrize("label, files", CC001_NEG, ids=[item[0] for item in CC001_NEG])
def test_cc001_negatives(label, files):
    _assert_no_rule(files, "CC-001")


CC002_POS = [
    (
        "stock-check-then-update",
        {
            "src/main/java/demo/StockDeductService.java": """
                package demo;

                @Service
                public class StockDeductService {
                    @Transactional(rollbackFor = Exception.class)
                    public void deductStock(Long skuId) {
                        Stock stock = stockMapper.selectBySkuId(skuId);
                        if (stock.getCount() > 0) {
                            stockMapper.updateCount(skuId, stock.getCount() - 1);
                        }
                    }
                }
            """,
        },
    ),
    (
        "balance-check-then-update",
        {
            "src/main/java/demo/AccountService.java": """
                package demo;

                @Service
                public class AccountService {
                    @Transactional(rollbackFor = Exception.class)
                    public void deductBalance(Long userId, BigDecimal amount) {
                        Account account = accountMapper.selectByUserId(userId);
                        if (account.getBalance().compareTo(amount) >= 0) {
                            accountMapper.updateBalance(userId, account.getBalance().subtract(amount));
                        }
                    }
                }
            """,
        },
    ),
    (
        "existence-check-then-insert",
        {
            "src/main/java/demo/OrderCreateService.java": """
                package demo;

                @Service
                public class OrderCreateService {
                    @Transactional(rollbackFor = Exception.class)
                    public void createOrder(Order order) {
                        Order existing = orderMapper.selectByOrderNo(order.getOrderNo());
                        if (existing == null) {
                            orderMapper.insert(order);
                        }
                    }
                }
            """,
        },
    ),
]


@pytest.mark.parametrize("label, files", CC002_POS, ids=[item[0] for item in CC002_POS])
def test_cc002_positives(label, files):
    _assert_rule(files, "CC-002")


CC002_NEG = [
    (
        "atomic-conditional-update",
        {
            "src/main/resources/mapper/StockMapper.xml": """
                <mapper namespace="demo.StockMapper">
                    <update id="decreaseIfEnough">
                        UPDATE stock
                        SET count = count - #{quantity}
                        WHERE sku_id = #{skuId}
                          AND count &gt;= #{quantity}
                    </update>
                </mapper>
            """,
            "src/main/java/demo/StockService.java": """
                package demo;

                @Service
                public class StockService {
                    @Transactional(rollbackFor = Exception.class)
                    public void deduct(Long skuId, int quantity) {
                        int updated = stockMapper.decreaseIfEnough(skuId, quantity);
                        if (updated == 0) {
                            throw new BizException("库存不足");
                        }
                    }
                }
            """,
        },
    ),
    (
        "synchronized-method",
        {
            "src/main/java/demo/StockDeductService.java": """
                package demo;

                @Service
                public class StockDeductService {
                    public synchronized void deductStock(Long skuId) {
                        Stock stock = stockMapper.selectBySkuId(skuId);
                        if (stock.getCount() > 0) {
                            stockMapper.updateCount(skuId, stock.getCount() - 1);
                        }
                    }
                }
            """,
        },
    ),
    (
        "select-for-update",
        {
            "src/main/java/demo/StockDeductService.java": """
                package demo;

                @Service
                public class StockDeductService {
                    @Transactional(rollbackFor = Exception.class)
                    public void deductStock(Long skuId) {
                        Stock stock = stockMapper.selectBySkuIdForUpdate(skuId);
                        if (stock.getCount() > 0) {
                            stockMapper.updateCount(skuId, stock.getCount() - 1);
                        }
                    }
                }
            """,
        },
    ),
]


@pytest.mark.parametrize("label, files", CC002_NEG, ids=[item[0] for item in CC002_NEG])
def test_cc002_negatives(label, files):
    _assert_no_rule(files, "CC-002")


# ---------------------------------------------------------------------------
# SE-001
# ---------------------------------------------------------------------------


def _vo_and_controller(vo_fields: str, return_type: str = "OrderVO", class_name: str = "OrderVO") -> dict[str, str]:
    return {
        f"src/main/java/demo/{class_name}.java": f"""
            package demo;

            public class {class_name} {{
                {vo_fields}
            }}
        """,
        "src/main/java/demo/OrderController.java": f"""
            package demo;

            @RestController
            public class OrderController {{
                @GetMapping("/api/orders/{{id}}")
                public {return_type} getOrder(Long id) {{
                    return orderService.getOrderVO(id);
                }}
            }}
        """,
    }


SE001_POS = [
    (
        "vo-long-id-fields",
        _vo_and_controller(
            """
            private Long orderId;
            private Long userId;
            private String status;
            """
        ),
    ),
    (
        "single-id-and-member-id",
        _vo_and_controller(
            """
            private Long id;
            private Long memberId;
            private String couponName;
            """,
            return_type="MemberCouponVO",
            class_name="MemberCouponVO",
        ),
    ),
    (
        "generic-list-return-type",
        _vo_and_controller(
            """
            private Long id;
            private Long skuId;
            """,
            return_type="List<OrderVO>",
        ),
    ),
]


@pytest.mark.parametrize("label, files", SE001_POS, ids=[item[0] for item in SE001_POS])
def test_se001_positives(label, files):
    _assert_rule(files, "SE-001")


SE001_NEG = [
    (
        "per-field-string-serialization-annotations",
        _vo_and_controller(
            """
            @JsonSerialize(using = ToStringSerializer.class)
            private Long orderId;

            @JsonFormat(shape = JsonFormat.Shape.STRING)
            private Long userId;

            private String merchantId;
            private Long totalCount;
            """
        ),
    ),
    (
        "global-jackson-long-to-string",
        {
            **_vo_and_controller(
                """
                private Long orderId;
                private Long userId;
                """
            ),
            "src/main/java/demo/JacksonConfig.java": """
                package demo;

                @Configuration
                public class JacksonConfig {
                    @Bean
                    public Jackson2ObjectMapperBuilderCustomizer longToStringCustomizer() {
                        return builder -> builder.serializerByType(
                                Long.class, ToStringSerializer.instance);
                    }
                }
            """,
        },
    ),
    (
        "non-id-long-fields",
        _vo_and_controller(
            """
            private Long totalCount;
            private Long timestamp;
            private Long paid;
            private String merchantId;
            """
        ),
    ),
    (
        "vo-not-returned-by-controller",
        {
            "src/main/java/demo/OrderVO.java": """
                package demo;

                public class OrderVO {
                    private Long orderId;
                    private Long userId;
                }
            """,
        },
    ),
]


@pytest.mark.parametrize("label, files", SE001_NEG, ids=[item[0] for item in SE001_NEG])
def test_se001_negatives(label, files):
    _assert_no_rule(files, "SE-001")


def test_se001_reports_each_long_id_field_line():
    files = _vo_and_controller(
        """
        private Long orderId;
        private Long userId;
        private String status;
        """
    )
    candidates = [c for c in _run(files) if c.rule_id == "SE-001"]
    assert [(c.line_start, c.line_end) for c in candidates] == [(5, 5), (6, 6)]


# ---------------------------------------------------------------------------
# 引擎与 fixture 仓库验收
# ---------------------------------------------------------------------------


def test_rule_registry_matches_catalog_and_is_ordered():
    assert tuple(DETECTORS) == tuple(RULE_ORDER)
    assert set(DETECTORS) == set(RULE_CATALOG)
    assert len(RULE_ORDER) == 12


def _fixture_repo_diff() -> ParsedDiff:
    files: dict[str, str] = {}
    for path in sorted(FIXTURE_REPO.rglob("*")):
        if path.suffix not in {".java", ".xml"}:
            continue
        files[path.relative_to(FIXTURE_REPO).as_posix()] = path.read_text(encoding="utf-8")
    return _to_diff(files)


def test_fixture_repo_triggers_all_12_rules():
    parsed = _fixture_repo_diff()
    candidates = run_rules(parsed)
    triggered = {candidate.rule_id for candidate in candidates}
    assert triggered == set(RULE_ORDER)


def test_rule_engine_output_contract_and_determinism():
    parsed = _fixture_repo_diff()
    first = run_rules(parsed)
    second = run_rules(parsed)
    assert first == second
    assert first

    context = build_rule_context(parsed)
    context_files = {item.path: item for item in context.files}
    for candidate in first:
        file_ctx = context_files[candidate.file_path]
        assert 1 <= candidate.line_start <= candidate.line_end <= file_ctx.max_new_line
        assert file_ctx.has_added(candidate.line_start, candidate.line_end)
        assert candidate.title.strip()
        assert candidate.evidence.strip()
        assert candidate.suggestion.strip()
        prediction = candidate.to_prediction()
        spec = RULE_CATALOG[candidate.rule_id]
        assert prediction.rule_id == candidate.rule_id
        assert prediction.file_path == candidate.file_path
        assert prediction.line_start == candidate.line_start
        assert prediction.line_end == candidate.line_end
        assert prediction.severity == spec.severity
        assert prediction.confidence == 1.0
        assert prediction.source == "rule"
        assert prediction.status == "open"
        assert prediction.suggestion.strip()

    predictions = produce_predictions(parsed)
    assert [p.to_finding() for p in predictions] == [c.to_prediction().to_finding() for c in first]


def test_rules_package_has_no_llm_or_network_dependencies():
    rules_dir = ROOT / "src" / "repoguard" / "rules"
    forbidden = ("openai", "anthropic", "requests", "httpx", "urllib", "socket", "http.client")
    for path in rules_dir.glob("*.py"):
        source = path.read_text(encoding="utf-8").lower()
        for token in forbidden:
            assert token not in source, f"{path.name} unexpectedly references {token!r}"
