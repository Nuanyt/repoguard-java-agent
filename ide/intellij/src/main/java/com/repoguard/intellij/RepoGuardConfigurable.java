package com.repoguard.intellij;

import com.intellij.openapi.options.Configurable;
import com.intellij.ui.components.JBLabel;
import com.intellij.ui.components.JBPasswordField;
import com.intellij.ui.components.JBTextField;
import com.intellij.util.ui.FormBuilder;
import org.jetbrains.annotations.Nls;
import org.jetbrains.annotations.Nullable;

import javax.swing.JCheckBox;
import javax.swing.JComponent;
import javax.swing.JPanel;

/** Settings page: optional descriptor path or manual loopback address/port/token. */
public final class RepoGuardConfigurable implements Configurable {
    private JBTextField bridgeFileField;
    private JBTextField hostField;
    private JBTextField portField;
    private JBPasswordField tokenField;
    private JCheckBox autoConnectBox;

    @Override
    public @Nls String getDisplayName() {
        return "RepoGuard";
    }

    @Override
    public @Nullable JComponent createComponent() {
        bridgeFileField = new JBTextField();
        hostField = new JBTextField();
        portField = new JBTextField();
        tokenField = new JBPasswordField();
        autoConnectBox = new JCheckBox("激活时自动尝试连接本地工作台（仅发送元数据，不自动扫描）");
        JPanel panel = FormBuilder.createFormBuilder()
                .addLabeledComponent(new JBLabel("IDE Bridge 运行描述文件（可选）"), bridgeFileField, 1, false)
                .addComponentToRightColumn(new JBLabel("留空时读取项目 .repoguard/run/ide-bridge.json"))
                .addLabeledComponent(new JBLabel("本机回环地址（可选）"), hostField, 1, false)
                .addComponentToRightColumn(new JBLabel("仅支持 127.0.0.1 / localhost / ::1"))
                .addLabeledComponent(new JBLabel("端口（可选）"), portField, 1, false)
                .addLabeledComponent(new JBLabel("会话令牌（可选，不回显）"), tokenField, 1, false)
                .addComponent(autoConnectBox)
                .addComponentFillVertically(new JPanel(), 0)
                .getPanel();
        reset();
        return panel;
    }

    @Override
    public boolean isModified() {
        RepoGuardSettings.State state = RepoGuardSettings.getInstance().getState();
        if (state == null) {
            return true;
        }
        return !safe(bridgeFileField).equals(state.bridgeFile == null ? "" : state.bridgeFile)
                || !safe(hostField).equals(state.host == null ? "" : state.host)
                || !safe(portField).equals(state.port <= 0 ? "" : String.valueOf(state.port))
                || !String.valueOf(tokenField == null ? new char[0] : tokenField.getPassword()).equals(state.token == null ? "" : state.token)
                || (autoConnectBox != null && autoConnectBox.isSelected() != state.autoConnect);
    }

    @Override
    public void apply() {
        RepoGuardSettings.State state = RepoGuardSettings.getInstance().getState();
        if (state == null) {
            return;
        }
        state.bridgeFile = safe(bridgeFileField).trim();
        state.host = safe(hostField).trim();
        String portText = safe(portField).trim();
        int port = 0;
        if (!portText.isEmpty()) {
            try {
                port = Integer.parseInt(portText);
            } catch (NumberFormatException ignored) {
                port = 0;
            }
        }
        state.port = (port >= 1 && port <= 65535) ? port : 0;
        state.token = String.valueOf(tokenField == null ? new char[0] : tokenField.getPassword()).trim();
        state.autoConnect = autoConnectBox == null || autoConnectBox.isSelected();
    }

    @Override
    public void reset() {
        RepoGuardSettings.State state = RepoGuardSettings.getInstance().getState();
        if (state == null) {
            return;
        }
        if (bridgeFileField != null) {
            bridgeFileField.setText(state.bridgeFile == null ? "" : state.bridgeFile);
        }
        if (hostField != null) {
            hostField.setText(state.host == null ? "" : state.host);
        }
        if (portField != null) {
            portField.setText(state.port <= 0 ? "" : String.valueOf(state.port));
        }
        if (tokenField != null) {
            tokenField.setText(state.token == null ? "" : state.token);
        }
        if (autoConnectBox != null) {
            autoConnectBox.setSelected(state.autoConnect);
        }
    }

    @Override
    public void disposeUIResources() {
        bridgeFileField = null;
        hostField = null;
        portField = null;
        tokenField = null;
        autoConnectBox = null;
    }

    private static String safe(JBTextField field) {
        return field == null || field.getText() == null ? "" : field.getText();
    }
}
