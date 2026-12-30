"""ELL14K variant of the common linked acquisition form (no Kinesis motion commands)."""
from PySide6.QtWidgets import QMessageBox
from gui.tab_waveplate_acquisition import WaveplateAcquisitionTab

class ElliptecAcquisitionTab(WaveplateAcquisitionTab):
    project_mode = "waveplate_ell14"
    model_name = "ELL14K"
    driver_name = "ELL14K"

    def _build_waveplate_group(self):
        group = super()._build_waveplate_group()
        for widget in (self.manual_move_angle_spin,self.manual_move_button):
            widget.setToolTip("以实测位置为起点按圆周最短路径转动；恰好相差 180° 时取 +180°。")
        return group

    def _refresh_connection_status(self):
        super()._refresh_connection_status()
        ell = self.kinesis_controller
        if ell.fault:
            self.kinesis_connection_status.set_status("error","需人工核查")
            for b in (self.home_button,self.manual_move_button,self.start_button):
                b.setEnabled(False)

    def _verify_kinesis_connection(self,show_dialog=True):
        ok,message = self.kinesis_controller.verify_connection()
        if not ok and show_dialog:
            QMessageBox.warning(self,"ELL14K 尚未就绪",message)
        return ok

