package com.repoguard.fixture.mapper;

import java.sql.SQLException;
import java.util.List;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Select;

@Mapper
public interface OrderMapper {
    @Select("SELECT * FROM orders WHERE status = 1 ORDER BY ${orderBy}")
    List<Order> selectByKeyword(String keyword) throws SQLException;

    int insert(Order order);
}
