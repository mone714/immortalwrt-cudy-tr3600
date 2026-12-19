include $(TOPDIR)/rules.mk

PKG_NAME:=luci-app-tr3600-fan
PKG_VERSION:=2.0.0
PKG_RELEASE:=2
PKG_LICENSE:=MIT
include $(INCLUDE_DIR)/package.mk

define Package/luci-app-tr3600-fan
  SECTION:=luci
  CATEGORY:=LuCI
  SUBMENU:=3. Applications
  TITLE:=Cudy TR3600 cooling fan control
  DEPENDS:=+luci-base +rpcd +kmod-hwmon-pwmfan
  PKGARCH:=all
endef

define Package/luci-app-tr3600-fan/conffiles
/etc/config/tr3600_fan
endef

define Build/Compile
endef

define Package/luci-app-tr3600-fan/install
	$(CP) ./files/* $(1)/
	chmod 0755 $(1)/usr/libexec/tr3600-fan $(1)/usr/libexec/tr3600-wifi-temp $(1)/etc/init.d/tr3600-fan
	chmod 0755 $(1)/usr/libexec/rpcd/tr3600.fan
endef

$(eval $(call BuildPackage,luci-app-tr3600-fan))
