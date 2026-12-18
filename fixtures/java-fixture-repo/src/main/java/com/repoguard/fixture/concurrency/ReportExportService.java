package com.repoguard.fixture.concurrency;

import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import org.springframework.stereotype.Service;

@Service
public class ReportExportService {

    private final ExecutorService executor = Executors.newFixedThreadPool(8);

    public void export() {
        executor.submit(() -> doExport());
    }

    private void doExport() {
    }
}
