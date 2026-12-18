package com.repoguard.fixture.controller;

import java.util.List;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class OrderController {
    @Autowired
    private OrderService orderService;

    @GetMapping("/orders")
    public List<Order> listOrders(String keyword) {
        return orderService.search(keyword);
    }

    @PostMapping("/orders")
    public String create(Long userId) {
        OrderService.OrderRequest request = new OrderService.OrderRequest();
        request.setUserId(userId);
        return orderService.submit(request);
    }
}
