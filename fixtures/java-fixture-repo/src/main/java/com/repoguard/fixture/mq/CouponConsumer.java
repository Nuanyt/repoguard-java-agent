package com.repoguard.fixture.mq;

import org.springframework.amqp.rabbit.annotation.RabbitListener;
import org.springframework.stereotype.Component;

@Component
public class CouponConsumer {

    private final CouponMapper couponMapper;

    public CouponConsumer(CouponMapper couponMapper) {
        this.couponMapper = couponMapper;
    }

    @RabbitListener(queues = "coupon.grant")
    public void onMessage(CouponMessage message) {
        couponMapper.insert(new CouponRecord(message.getUserId(), message.getCouponId()));
    }
}
