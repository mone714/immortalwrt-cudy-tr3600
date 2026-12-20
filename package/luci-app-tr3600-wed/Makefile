include $(TOPDIR)/rules.mk

PKG_NAME:=luci-app-tr3600-wed
PKG_VERSION:=1.0.0
PKG_RELEASE:=1
PKG_LICENSE:=GPL-3.0-only
include $(INCLUDE_DIR)/package.mk

define Package/luci-app-tr3600-wed
  SECTION:=luci
  CATEGORY:=LuCI
  SUBMENU:=3. Applications
  TITLE:=Cudy TR3600 and TR3000 WED wireless offload switch
  DEPENDS:=+luci-base +rpcd-mod-file +firewall4
  PKGARCH:=all
endef

define Build/Compile
endef

define Package/luci-app-tr3600-wed/install
	$(CP) ./files/* $(1)/
	chmod 0755 $(1)/usr/libexec/tr3600-wed
endef

$(eval $(call BuildPackage,luci-app-tr3600-wed))
