package com.repoguard.fixture.persistence;

import java.util.List;
import org.springframework.stereotype.Service;

@Service
public class LoopQueryService {

    private final OrderItemMapper orderItemMapper;

    public LoopQueryService(OrderItemMapper orderItemMapper) {
        this.orderItemMapper = orderItemMapper;
    }

    public void fillItems(List<Order> orders) {
        for (Order order : orders) {
            order.setItems(orderItemMapper.selectByOrderId(order.getId()));
        }
    }
}
