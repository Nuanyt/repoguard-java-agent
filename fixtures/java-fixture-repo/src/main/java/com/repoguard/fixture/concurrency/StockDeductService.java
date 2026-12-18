package com.repoguard.fixture.concurrency;

import org.springframework.stereotype.Service;

@Service
public class StockDeductService {

    private final StockMapper stockMapper;

    public StockDeductService(StockMapper stockMapper) {
        this.stockMapper = stockMapper;
    }

    public void deductStock(Long skuId) {
        Stock stock = stockMapper.selectBySkuId(skuId);
        if (stock.getCount() > 0) {
            stockMapper.updateCount(skuId, stock.getCount() - 1);
        }
    }
}
