package com.repoguard.fixture.service;

import java.io.IOException;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;

@Service
public class OrderService {
    @Autowired
    private OrderMapper orderMapper;

    private final Map<String, Order> cache = new HashMap<>();

    @Transactional
    public String submit(OrderRequest request) {
        createOrder(request);
        return "ok";
    }

    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public void createOrder(OrderRequest request) {
        try {
            orderMapper.insert(request);
        } catch (RuntimeException ex) {
            throw new IllegalStateException("insert failed", ex);
        } finally {
            cache.remove(request.getId());
        }
    }

    @Transactional
    public List<Order> search(String keyword) throws IOException {
        List<Order> orders = orderMapper.selectByKeyword(keyword);
        orders.forEach(order -> cache.put(order.getId(), order));
        return orders;
    }

    private void refresh() {
        for (Order order : orderMapper.selectAll()) {
            cache.put(order.getId(), order);
        }
    }
}
