package com.repoguard.fixture.lock;

import java.util.concurrent.TimeUnit;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.stereotype.Service;

@Service
public class DistributedLockService {

    private final StringRedisTemplate redisTemplate;

    public DistributedLockService(StringRedisTemplate redisTemplate) {
        this.redisTemplate = redisTemplate;
    }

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

    private void business() {
    }
}
