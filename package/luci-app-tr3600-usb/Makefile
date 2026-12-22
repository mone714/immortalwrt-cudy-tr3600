include $(TOPDIR)/rules.mk

PKG_NAME:=luci-app-tr3600-usb
PKG_VERSION:=1.6.0
PKG_RELEASE:=1
PKG_LICENSE:=MIT
include $(INCLUDE_DIR)/package.mk

define Package/luci-app-tr3600-usb
  SECTION:=luci
  CATEGORY:=LuCI
  SUBMENU:=3. Applications
  TITLE:=Cudy TR3600 USB device and tethering manager
  DEPENDS:=+luci-base +rpcd +rpcd-mod-file +block-mount +firewall4 +usbutils +curl +ca-bundle
  PKGARCH:=all
endef

define Package/luci-app-tr3600-usb/conffiles
/etc/config/tr3600_usb
endef

define Build/Compile
endef

define Package/luci-app-tr3600-usb/install
	$(CP) ./files/* $(1)/
	chmod 0755 $(1)/usr/libexec/tr3600-failover $(1)/etc/init.d/tr3600-failover $(1)/etc/init.d/tr3600-usb
	chmod 0755 $(1)/usr/libexec/rpcd/tr3600.usb $(1)/etc/uci-defaults/90-tr3600-usb
endef

$(eval $(call BuildPackage,luci-app-tr3600-usb))
