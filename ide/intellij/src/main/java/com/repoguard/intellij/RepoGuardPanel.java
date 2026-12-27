package com.repoguard.intellij;

import com.intellij.openapi.project.Project;

import javax.swing.BorderFactory;
import javax.swing.JButton;
import javax.swing.JLabel;
import javax.swing.JPanel;
import javax.swing.JTextArea;
import java.awt.BorderLayout;
import java.awt.FlowLayout;
import java.awt.Font;

/** Tool window panel exposing connect/scan/status controls without showing source or token. */
final class RepoGuardPanel extends JPanel {
    private final RepoGuardService service;
    private final JLabel statusLabel = new JLabel();
    private final JTextArea hintArea = new JTextArea();

    RepoGuardPanel(Project project) {
        super(new BorderLayout(8, 8));
        this.service = project.getService(RepoGuardService.class);
        setBorder(BorderFactory.createEmptyBorder(8, 8, 8, 8));

        statusLabel.setText(service.statusSummary());
        add(statusLabel, BorderLayout.NORTH);

        JPanel buttons = new JPanel(new FlowLayout(FlowLayout.LEFT, 6, 0));
        JButton connect = new JButton("连接");
        connect.addActionListener(event -> service.connect());
        JButton current = new JButton("扫描当前文件");
        current.addActionListener(event -> service.scanCurrentFile());
        JButton selection = new JButton("扫描选区");
        selection.addActionListener(event -> service.scanSelection());
        JButton status = new JButton("刷新状态");
        status.addActionListener(event -> refresh());
        buttons.add(connect);
        buttons.add(current);
        buttons.add(selection);
        buttons.add(status);
        add(buttons, BorderLayout.CENTER);

        hintArea.setEditable(false);
        hintArea.setLineWrap(true);
        hintArea.setWrapStyleWord(true);
        hintArea.setFont(hintArea.getFont().deriveFont(Font.PLAIN, 12f));
        hintArea.setText("仅在手动点击“扫描当前文件/扫描选区”时发送编辑器缓冲区文本（包含未保存修改）。未连接时工作台仅能扫描磁盘文件，无法读取未保存内容。");
        add(hintArea, BorderLayout.SOUTH);
        service.addListener(this::refresh);
    }

    private void refresh() {
        if (!statusLabel.isShowing() && service == null) {
            return;
        }
        statusLabel.setText(service.statusSummary());
    }
}
