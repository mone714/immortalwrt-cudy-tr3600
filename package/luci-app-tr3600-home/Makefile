include $(TOPDIR)/rules.mk

PKG_NAME:=luci-app-tr3600-home
PKG_VERSION:=1.1.0
PKG_RELEASE:=1
PKG_LICENSE:=MIT
include $(INCLUDE_DIR)/package.mk

define Package/luci-app-tr3600-home
  SECTION:=luci
  CATEGORY:=LuCI
  SUBMENU:=3. Applications
  TITLE:=Cudy TR3600 and TR3000 home page with network topology
  DEPENDS:=+luci-base +rpcd +rpcd-mod-ucode +ucode +ucode-mod-fs +ucode-mod-uci +ucode-mod-ubus +ucode-mod-uloop +ucode-mod-rtnl +ucode-mod-nl80211
  PKGARCH:=all
endef

define Build/Compile
endef

define Package/luci-app-tr3600-home/install
	$(CP) ./files/* $(1)/
	chmod 0755 $(1)/usr/libexec/tr3600-home-history $(1)/usr/libexec/tr3600-wifi-temp $(1)/etc/init.d/tr3600-home
endef

$(eval $(call BuildPackage,luci-app-tr3600-home))
